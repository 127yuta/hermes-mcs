"""定期の送信境界（#942/#674/#677/#1194 の定期処理への登録）。

cron（mcs_outbound.sh）から1回ずつ起動し、承認済みの受付の引き取り（run_once）と
不明の照合（reconcile）を行う。出力の契約は他の cron ジョブと同じで、失敗時だけ
1行を stdout へ出す。

- 既定は無効: config.json の outbound_post.enabled が true のときだけ動く。
- sender（実際の POST の境界）と rooms（その時点の MCS の観測）はまだ実装されていない。
  sender がなければ何も送らず、witness も残さない（run_once の契約どおり）。
  rooms が空ならどの部屋も unverifiable で送れないため、観測の配線がない限り
  送信は起こらない。どちらも外部書込みの核心で、公開クライアントの静的調査が前提。
"""
import argparse
import sys
import time
from pathlib import Path

ALERT = "mcs outbound: 送信の定期処理に失敗しました"


def tick(db, *, cfg, witness_dir, now=None, sender=None, rooms=None):
    """1回分の処理。sender/rooms がなければ送出は起こらない。処理の一覧を返す。"""
    import homecare_outbound_sender as boundary

    now = time.time() if now is None else now
    checkers = boundary.sendable_checker(db, list(rooms or []))
    results = boundary.run_once(db, sender, witness_dir, cfg=cfg, now=now, checkers=checkers)
    review = boundary.reconcile(db, lambda receipt: None, witness_dir, now=now)
    return {"results": results, "reviewed": len(review["resolved"]), "in_review": len(review["review"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--witness-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        import mcs_util
        import homecare_store
        import homecare_catalog

        cfg = mcs_util.load_config_checked(missing_ok=True) or {}
        db = homecare_store.connect(args.db, homecare_catalog.registry(homecare_catalog.configured(cfg)).modules)
        try:
            tick(db, cfg=cfg, witness_dir=str(args.witness_dir))
        finally:
            db.close()
    except Exception as error:
        print(f"{ALERT}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
