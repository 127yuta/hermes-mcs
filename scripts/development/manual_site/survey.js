// Included only on the setup page. Never send or retain questionnaire answers.
function activateSurvey(compose, revision) {
  const sheet = document.querySelector(".worksheet");
  if (!(sheet instanceof HTMLElement) || sheet.dataset.revision !== revision) return;
  const form = sheet.querySelector("form");
  const copy = sheet.querySelector("button.copy");
  const output = sheet.querySelector("#prompt");
  const copied = sheet.querySelector("#copied");
  const summary = sheet.querySelector("#choice");
  const instructions = sheet.querySelector(".use");
  const scopes = {
    new: "初期設定までの導入を手伝ってもらう",
    resume: "中断した導入を一緒に再開する",
    update: "更新の計画を説明してもらう",
    recovery: "中断した更新の復旧手順を聞く",
  };
  if (!form || !(copy instanceof HTMLButtonElement) || !(output instanceof HTMLElement)) return;
  const answers = () => Object.fromEntries(new FormData(form));
  // Keep the complete, labelled example if this browser cannot read the form.
  try {
    answers();
  } catch {
    return;
  }
  let change = 0;

  function update() {
    const purpose = form.querySelector("input[name=purpose]:checked")?.getAttribute("value");
    const access = form.querySelector("input[name=access]:checked")?.getAttribute("value");
    const scopeLabel = Object.getOwnPropertyDescriptor(scopes, purpose)?.value;
    for (const group of form.querySelectorAll("fieldset")) {
      const hidden = group.name === "scope-group" ? !scopeLabel
        : group.name !== "purpose-group" && purpose !== "new";
      group.hidden = hidden;
      group.disabled = hidden;
    }
    form.querySelector("input[value=assist] + span b").textContent =
      purpose === "new" && access === "undecided"
        ? "端末ごとの使い方の違いを聞く" : scopeLabel ?? "";
    let text;
    try {
      text = compose(answers());
    } catch {
      change++;
      copied.textContent = "";
      output.textContent = "";
      output.setAttribute("hidden", "");
      instructions.setAttribute("hidden", "");
      copy.setAttribute("disabled", "");
      summary.textContent = "選択を確認できません。最初の選択に戻して、もう一度選んでください。";
      return;
    }
    output.removeAttribute("hidden");
    instructions.removeAttribute("hidden");
    const choices = [...form.querySelectorAll("fieldset:not([disabled]) input:checked + span b")];
    summary.textContent = choices.map(option => option.textContent).join(" ／ ");
    if (output.textContent !== text) {
      change++;
      copied.textContent = "";
      output.textContent = text;
      output.scrollTop = 0;
    }
    if (!copy.hasAttribute("aria-busy")) copy.removeAttribute("disabled");
  }

  copy.addEventListener("click", async () => {
    if (!output.textContent || copy.disabled) return;
    // A restored radio selection can precede its change/pageshow event.
    const previous = output.textContent;
    update();
    if (!output.textContent) return;
    if (previous !== output.textContent) {
      copied.textContent = "選択に合わせて依頼文を更新しました。内容を確認し、もう一度コピーしてください。";
      return;
    }
    const started = change;
    copy.setAttribute("disabled", "");
    copy.setAttribute("aria-busy", "true");
    copied.textContent = "";
    let written = false;
    try {
      await navigator.clipboard.writeText(output.textContent);
      written = true;
    } catch {
      // Offer manual selection only after checking for a restored answer.
    }
    copy.removeAttribute("aria-busy");
    update();
    if (!output.textContent) return;
    if (started !== change) {
      copied.textContent = "選択が変わりました。今の依頼文をもう一度コピーしてください。";
    } else if (written) {
      copied.textContent = "依頼文をコピーしました。";
    } else {
      copied.textContent = "依頼文の全文を選択して、手動でコピーしてください。";
      output.focus();
      try {
        const selection = window.getSelection?.();
        selection?.selectAllChildren?.(output);
        if (selection?.toString().trim() === output.textContent.trim()) {
          copied.textContent = "自動コピーができません。選択した依頼文を手動でコピーしてください。";
        }
      } catch {
        // The full text and manual instructions remain available.
      }
    }
  });
  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("change", update);
  form.addEventListener("reset", () => requestAnimationFrame(update));
  window.addEventListener("pageshow", update);
  window.addEventListener("beforeprint", update);
  update();
  for (const element of sheet.querySelectorAll(".back-form, button.copy, form")) {
    element.removeAttribute("hidden");
  }
  sheet.querySelector("#standard").setAttribute("hidden", "");
}
