"""Discord presentation choices for MCS cards and clicker-only answers.

The runner-side half of Discord's layout; Components V2 is built by
adapters/discord/cards.py. Shared safety stays in notify_cards/adapters.
"""
from __future__ import annotations

from adapters.common.card_budget import (
    MAX_TOTAL_TEXT as FACE_TEXT_MAX,
    blocks_cost,
    divider_cost,
    footer_cost,
    original_cost as _original_cost,
    subtext_cost,
)
from discord_escape import escape_md


def literal(text: str) -> str:
    return escape_md(text)


def parts_text(parts: dict) -> str:
    """Markdown heading and ``-#`` subtext footer; staff text escaped to
    literal text of the same length so it cannot render as markup."""
    import notify_render
    return notify_render.render_text(parts, head="## {}", lit=literal,
                                     footer="-# {}")


# Card behaviour (read by notify_cards; Discord messages are editable
# and the card owns a native thread).
EDITABLE = True
ALWAYS_THREAD = False
MORE_BUTTON = False
DRUG_ROW_NEEDS_THREAD = False  # ephemeral answers work without a thread
SOURCE_THREAD = True
THREAD_DRUG_ACTIONS = True     # 💊 buttons on the thread body post
CAPTION = "header"


def face(containers, footer, op, cfg):
    return containers, footer

THREAD_HEAD_PATIENT = False    # replies sit under the patient card


def card_link(card) -> str | None:
    """A jump link to the delivered card message."""
    if not card["message_id"] or not card["channel_id"]:
        return None
    return ("https://discord.com/channels/"
            f"{card['guild_id'] or '@me'}/{card['channel_id']}/"
            f"{card['message_id']}")


def owner_label(owner: str, member_names) -> str:
    return owner

POST_ACTIONS = True           # 💊 button beside each medication post
ACCENT_URGENT = True          # red container edge on an urgent card

# Thread cards show each shown post's stamp row and, under
# chat_format_version=1, its whole original on the card face; posts that
# do not fit keep their thread post (Components V2 has no collapsible
# block). adapters/discord/cards.py drops stamp rows when the face would
# exceed its component/text budget; originals are never dropped there.
BODY_ON_FACE = False
FACE_STAMPS = True
# Rows that do not fit the face remain on their post in the companion thread.
STAMP_DETAILS = True
CHAT_BODY_ON_FACE = True
FACE_ORIGINAL_MAX = 3990      # one TextDisplay minus the "> " quote prefix
BLOCK_MAX = 36                # conservative under spec MAX_COMPONENTS=40


def face_text_cost(parts, face_posts=()) -> int:
    """Plan the Discord face with the same text accounting as the receiving worker."""
    n = blocks_cost(parts["containers"]) + footer_cost(parts.get("footer") or [])
    if parts.get("section_divider_version") == 1:
        n += divider_cost(parts["containers"])
    return (n + sum(subtext_cost(line) for post in face_posts for line in post["stamps"])
            + sum(_original_cost(post["original"]) for post in face_posts if post.get("original")))


def face_block_count(parts, face_posts=(), *, slots=0) -> int:
    """Upper bound on the components adapters/discord/cards.build_view
    emits for this face: the Container, one TextDisplay per zone (zone
    text stays within MAX_TEXT under FACE_TEXT_MAX), the Separators, each
    post-action Section as build_view's too_big counts it (``slots`` × 3),
    footer displays and every action-row item."""
    zones = 1 + sum(1 for c in parts["containers"]
                    if c.get("rule") and c.get("type") != "meta")
    foot = sum(len(ln) + 4 for c in parts.get("footer") or []
               if c["type"] == "text" for ln in c["text"].splitlines())
    buttons = sum(len(row) for row in parts.get("action_rows") or [])
    return (1 + zones                  # Container + >=1 TextDisplay per zone
            + zones + 1                # Separators: zones-1 + footer + rows
            + ((foot + FACE_TEXT_MAX - 1) // FACE_TEXT_MAX if FACE_TEXT_MAX else foot)
            + 3 * slots                # post-action Sections
            + 3 + buttons + 2)         # <=3 ActionRows + select/picker + items
