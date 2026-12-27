"use strict";

// Only link to the actual fixed rows on this page. The post opener owns navigation and the return position.
function briefDigest(groups, places, created, sections) {
  const current = careScopeGuard();
  const box = el("section", null, "previsit-part brief-digest actor-restricted");
  box.refreshActor = box.refreshActorRead = () => {if (!current()) box.remove();};
  const locate = ref => {
    if (!Number.isSafeInteger(ref?.message_id) || ref.message_id < 1 ||
        (ref.project_id != null && (!Number.isSafeInteger(ref.project_id) || ref.project_id < 1))) return null;
    const place = Object.hasOwn(places, ref.section) && places[ref.section];
    if (!place || Number(place.target.dataset.page)) return null;
    return place.target.querySelector(`[data-post="${rowPost(ref)}"]`);
  };
  for (const item of Array.isArray(groups) ? groups : []) {
    if (!item?.quote || !Array.isArray(item.refs) || item.refs.length < 2 ||
        new Set(item.refs.map(ref => ref?.section)).size !== item.refs.length) continue;
    const targets = item.refs.map(locate);
    if (targets.some((button, i) => !button || rowPost(item.refs[i]) !== rowPost(item.refs[0]) ||
        button.closest(".panel-item")?.querySelector("blockquote")?.textContent !== item.quote)) continue;
    if (!box.children.length) {
      const known = sections.length === Object.keys(places).length && sections.every(view =>
        Number.isSafeInteger(view.total) && view.total >= view.items.length &&
        (view.items.length || !/未確認|確認でき/.test(view.empty)));
      const count = known ? "全" + sections.reduce((n, view) => n + view.total, 0) + "件" : "全件数は未確認";
      box.append(el("h4", "同じ投稿からの引用（自動整理）"),
        el("p", Number.isFinite(created) ? postTime(created) + " 作成" : "作成時刻は未確認", "hc-quiet"),
        el("p", "下の一覧は" + count + "（同じ投稿の重複を含む）。各欄から原文を開けます。", "hc-quiet"));
    }
    const links = el("div", null, "panel-item-meta", el("small", `${targets.length}か所`));
    targets.forEach((button, i) => {
      const ref = item.refs[i], jump = el("button", places[ref.section].title, "text-button", {type: "button"});
      jump.onclick = () => {
        if (!current() || !box.isConnected || locate(ref) !== button) return;
        button.focus({preventScroll: true});
        button.closest(".panel-item").scrollIntoView({block: "center"});
      };
      links.append(jump);
    });
    box.append(el("div", null, "previsit-lines", el("p", item.quote), links));
  }
  if (!box.children.length) box.hidden = true;
  return box;
}
