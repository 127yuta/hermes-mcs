# shellcheck shell=sh
# Sourced only by the verified install.sh after preflight and write guards.
: "${_fresh_authorized?}" "${_legacy_uninitialized?}" "${_fresh_data_info?}"
: "${RECOVERY_DIR:?}" "${SETUP:?}" "${CONFIG_CONFIGURED?}" "${_runtime_switched?}"

# Stage 4's files: the pinned Qwen weights and the MCS launch definition. Sets _changed when the
# definition was rewritten. Needs MCS_PY and RUN_LOG_HELPER; never starts or stops the AI server.
prepare_llama_files() {
    LLAMA_BIN="$(command -v llama-server || true)"
    if [ -z "$LLAMA_BIN" ] && command -v brew >/dev/null 2>&1; then
        LLAMA_BIN="$(brew --prefix)/bin/llama-server"
    fi
    if [ -z "$LLAMA_BIN" ] || [ ! -x "$LLAMA_BIN" ]; then
        die "llama-server が見つかりません。brew install llama.cpp で導入して再実行してください（別サーバーをポート8080で動かす場合は --no-llm）"
    fi
    if model_profile_is_qwen4 "$MODEL_PROFILE" && ! llama_qwen4_ready "$LLAMA_BIN"; then
        die "Qwen4 には llama.cpp 1.1.1 以降が必要です（版を確認できない独自ビルドも含む）。brew upgrade llama.cpp で更新するか、MCS_LOCAL_MODEL=qwen3.5-9b で軽量モデルを選んで install.sh を再実行してください。モデルの取得は開始していません"
    fi
    fetch_model_file() {
        _fm_name="$1"
        _fm_url="$2"
        _fm_sha="$3"
        _fm_size="$4"
        if [ -n "$MODEL_SHA256_OVERRIDE" ]; then _fm_sha="$MODEL_SHA256_OVERRIDE"; fi
        _fm_path="$MODEL_DIR/$_fm_name"
        if [ -f "$_fm_path" ]; then
            _got="$(shasum -a 256 < "$_fm_path" | awk '{print $1}')"
            if [ "$_got" != "$_fm_sha" ]; then
                die "既存モデルの整合性が確認できません（SHA256: ${_got}）。ファイルは保持しました。出典と内容を確認し、固定版のモデルを別途準備して再実行してください（別サーバーを使う場合は --no-llm）: $_fm_path"
            fi
            skip "AI モデルは取得済みで、整合性を確認しました"
            return 0
        fi
        printf '  AI モデルを取得中（%s・全体で%s、中断後に再開できます）: %s\n' \
            "$MODEL_NAME" "$MODEL_SIZE_TEXT" "$_fm_path"
        mkdir -p "$MODEL_DIR"
        # .part is kept on failure so the next run resumes (-C -).
        # A .part that already holds every byte (interrupted between
        # the transfer and the rename) is not re-requested: a range
        # past the end answers 416 and would fail every re-run.
        _have=0; _want=""
        if [ -e "$_fm_path.part" ] || [ -L "$_fm_path.part" ]; then
            model_part_usable "$_fm_path.part" \
                || die "取得途中のファイルが通常の単独ファイルではありません。リンクや保存先を確認してください: $_fm_path.part"
            _have="$(wc -c < "$_fm_path.part" | tr -d ' ')"
            case "$_have" in ''|*[!0-9]*) _have=0 ;; esac
        fi
        if [ -n "$MODEL_SHA256_OVERRIDE" ] && [ -f "$_fm_path.part" ]; then
            _want="$(curl -fsIL -m 60 --retry 3 "$_fm_url" 2>/dev/null \
                | tr -d '\r' | awk '
                    toupper($1) ~ /^HTTP\// { code=$2; v=""; bad=0; next }
                    tolower($1) == "content-length:" {
                        if (NF != 2 || (v != "" && v != $2)) bad=1
                        v=$2
                    }
                    END { if (code == "200" && !bad) print v }
                ')"
            case "$_want" in ''|*[!0-9]*) _want="" ;; esac
        fi
        _complete_part=0
        if [ -n "$MODEL_SHA256_OVERRIDE" ]; then
            # Hash overrides exist for synthetic and verification runs, whose
            # bytes need not have the production GGUF's exact size. Keep the
            # old HEAD-length completion rule only on that explicitly opted-in path.
            if [ "$_have" -gt 0 ] && [ -n "$_want" ] && [ "$_have" = "$_want" ]; then
                _complete_part=1
            fi
        else
            if [ "$_have" -gt "$_fm_size" ]; then
                die "取得途中のファイルが固定版の容量を超えています: $_fm_path.part。内容を確認して削除し、install.sh を再実行してください"
            fi
            if [ "$_have" -gt 0 ] && [ "$_have" = "$_fm_size" ]; then
                _complete_part=1
            fi
        fi
        if [ "$_complete_part" -eq 1 ]; then
            printf '  取得途中のファイルは全容量を取得済みです（%s バイト）\n' "$_have"
        else
            # Keep about 1 GB free beside the remaining bytes. The exact
            # pinned size bounds production downloads without a HEAD request.
            if [ -n "$MODEL_SHA256_OVERRIDE" ]; then
                if [ -n "$_want" ] && [ "$_want" -ge "$_have" ]; then
                    _rem_bytes=$((_want - _have))
                else
                    _rem_bytes=6442450944
                fi
            else
                _rem_bytes=$((_fm_size - _have))
            fi
            _need_kb=$(( _rem_bytes / 1024 + 1048576 ))
            _free_kb="$(df -Pk "$MODEL_DIR" 2>/dev/null | awk 'NR==2 {print $4}')"
            case "$_free_kb" in ''|*[!0-9]*)
                die "$MODEL_DIR の空き容量を確認できません。モデルの取得は開始していません" ;;
            esac
            [ "$_free_kb" -ge "$_need_kb" ] \
                || die "$MODEL_DIR の空き容量が不足しています（空き約 $((_free_kb / 1048576)) GB、必要約 $(((_need_kb + 1048575) / 1048576)) GB）。空き容量を増やして install.sh を再実行してください。取得途中のファイルは保持しています"
            # A stalled transfer stops (and resumes on re-run) instead of waiting forever.
            curl -fL --retry 5 --retry-delay 5 -C - --speed-limit 1024 --speed-time 300 --progress-bar \
                    -o "$_fm_path.part" "$_fm_url" \
                || die "モデル取得に失敗しました。install.sh を再実行すると再開します（途中のファイル: $_fm_path.part）"
        fi
        _got="$(shasum -a 256 < "$_fm_path.part" | awk '{print $1}')"
        if [ "$_got" != "$_fm_sha" ]; then
            rm -f "$_fm_path.part"
            die "モデルの整合性が確認できません（SHA256: ${_got}）。取得途中のファイルを削除しました。install.sh を再実行してください"
        fi
        mv -f "$_fm_path.part" "$_fm_path"
        ok "AI モデルを取得しました"
    }
    # The model directory follows the runtime mode, so a switch — or the
    # later removal of the other runtime — orphans pinned files already
    # fetched for it. Reaching this branch means the hermes-managed
    # server's registration is gone rather than merely unloaded (a plist
    # file left behind loads again at every login and keeps this branch
    # out of reach), so no consumer can come back for the files: they
    # move over instead of downloading again — but only after the same
    # integrity pin passes: a partial or foreign file stays behind for
    # the normal fetch. Whatever is missing or unreadable falls through
    # to the download path as before.
    if [ "$SKIP_LLM" -eq 0 ]; then
        _prev_model_dir="$(model_prev_dir)"
        # The same directory reached through a symlink is no other mode's
        # copy: comparing the resolved paths keeps its files untouched.
        _prev_real="$(cd "$_prev_model_dir" 2>/dev/null && pwd -P || :)"
        _model_real="$(cd "$MODEL_DIR" 2>/dev/null && pwd -P || :)"
        if [ "$_prev_model_dir" != "$MODEL_DIR" ] && [ -d "$_prev_model_dir" ] && [ ! -L "$_prev_model_dir" ] \
                && [ "$_prev_real" != "$_model_real" ]; then
            _moved_any=0
            # The MCS-managed server of the previous mode keeps its loaded
            # launch definition — and its KeepAlive relaunch path — until a
            # reload this run may defer while it serves. A repair only
            # restores the current files. Never retire the other mode's
            # path, even if its server is down during a comparison.
            _mig_keep_old="$REPAIR_LLM"
            if loaded ai.mcs.llamaserver \
                    && launchctl print "gui/$(id -u)/ai.mcs.llamaserver" 2>/dev/null \
                       | grep -F -q -- "$_prev_model_dir/"; then
                _mig_keep_old=1
            fi
            while IFS='|' read -r _mig_file _mig_url _mig_sha _mig_size; do
                [ -n "$_mig_file" ] || continue
                if [ -n "$MODEL_SHA256_OVERRIDE" ]; then _mig_sha="$MODEL_SHA256_OVERRIDE"; fi
                _mig_src="$_prev_model_dir/$_mig_file"
                _mig_dst="$MODEL_DIR/$_mig_file"
                # Only a real second hard link — never a symlink that -ef
                # follows to the same bytes — may let the old path go.
                if [ -f "$_mig_src" ] && [ ! -L "$_mig_src" ] && [ ! -L "$_mig_dst" ] \
                        && [ "$_mig_src" -ef "$_mig_dst" ] \
                        && [ -n "$(find "$_mig_src" -prune -links +1 2>/dev/null)" ]; then
                    # A link kept for a server that still named the old
                    # path; it is released once that server no longer runs.
                    if [ "$_mig_keep_old" -eq 0 ]; then rm -f "$_mig_src"; fi
                elif [ -f "$_mig_src" ] && [ ! -L "$_mig_src" ] \
                        && [ ! -e "$_mig_dst" ] && [ ! -L "$_mig_dst" ]; then
                    _mig_got="$(shasum -a 256 < "$_mig_src" 2>/dev/null | awk '{print $1}')"
                    if [ -n "$_mig_got" ] && [ "$_mig_got" = "$_mig_sha" ]; then
                        mkdir -p "$MODEL_DIR"
                        if [ "$_mig_keep_old" -eq 1 ]; then
                            # A hard link shares the verified bytes without
                            # taking the old path from a loaded server whose
                            # KeepAlive relaunch still names it; across
                            # volumes nothing moves and the file downloads.
                            if ln "$_mig_src" "$_mig_dst" 2>/dev/null; then
                                _moved_any=1
                                ok "前の保存先の AI モデルを共有しました（元の場所にも残します）: $_mig_file"
                            fi
                        elif mv "$_mig_src" "$_mig_dst"; then
                            _moved_any=1
                            ok "前の保存先から AI モデルを移動しました: $_mig_file"
                        else
                            warn "AI モデルを移動できませんでした: ${_mig_file}。改めて取得します"
                        fi
                    fi
                fi
            done <<EOF_MIGRATE_SPECS
$MODEL_SPECS
EOF_MIGRATE_SPECS
            if [ "$_moved_any" -eq 1 ]; then
                sum "4/6 ローカルAI:      前の保存先のモデルを再利用"
            fi
        fi
    fi
    # Budget the whole set before the first byte of a split model: failing
    # the last shard after tens of GB is worse than failing before the first.
    # The directory is created first: on a clean Mac df cannot report a path
    # that does not exist yet.
    if [ -z "$MODEL_SHA256_OVERRIDE" ]; then
        mkdir -p "$MODEL_DIR"
        _missing_total="$(model_missing_bytes)"
        if [ "$_missing_total" -gt 0 ]; then
            _need_kb=$(( _missing_total / 1024 + 1048576 ))
            _free_kb="$(df -Pk "$MODEL_DIR" 2>/dev/null | awk 'NR==2 {print $4}')"
            case "$_free_kb" in ''|*[!0-9]*)
                die "$MODEL_DIR の空き容量を確認できません。モデルの取得は開始していません" ;;
            esac
            [ "$_free_kb" -ge "$_need_kb" ] \
                || die "$MODEL_DIR の空き容量が不足しています（空き約 $((_free_kb / 1048576)) GB、モデル全体で必要約 $(((_need_kb + 1048575) / 1048576)) GB）。空き容量を増やして install.sh を再実行してください。モデルの取得は開始していません"
        fi
    fi
    while IFS='|' read -r _model_file _model_url _model_sha _model_size; do
        [ -n "$_model_file" ] || continue
        fetch_model_file "$_model_file" "$_model_url" "$_model_sha" "$_model_size"
    done <<EOF_MODEL_SPECS
$MODEL_SPECS
EOF_MODEL_SPECS
    mkdir -p "$AGENTS_DIR" "$RUNTIME_HOME/logs"
    MODEL_EXTRA_ARGS_XML=""
    if model_profile_is_qwen4 "$MODEL_PROFILE"; then
        # Qwen4 keeps its large engram on SSD and uses the embedded MTP
        # head; MCS requests are structured/non-thinking work.
        MODEL_EXTRA_ARGS_XML="$(printf '%s\n' \
            '    <string>--load-mode</string><string>mmap</string>' \
            '    <string>--lazy-mode</string><string>on</string>' \
            '    <string>-ot</string><string>per_layer_token_embd=CPU</string>' \
            '    <string>--spec-type</string><string>draft-mtp</string>' \
            '    <string>--spec-draft-n-max</string><string>2</string>' \
            '    <string>--reasoning</string><string>off</string>' \
            '    <string>--temp</string><string>0.7</string>' \
            '    <string>--top-p</string><string>0.8</string>' \
            '    <string>--top-k</string><string>20</string>' \
            '    <string>--min-p</string><string>0.0</string>' \
            '    <string>--presence-penalty</string><string>1.5</string>')"
    fi
    # Qwen4 sets its own --spec-type above; any other model keeps ngram-simple
    # at its original place so its rendered plist stays byte-identical.
    SPEC_TYPE_ARGS_XML='    <string>--spec-type</string><string>ngram-simple</string>'
    if model_profile_is_qwen4 "$MODEL_PROFILE"; then SPEC_TYPE_ARGS_XML=""; fi
    LOG_VERBOSITY_ARGS_XML=""
    if llama_log_verbosity_warn_ready "$LLAMA_BIN"; then
        LOG_VERBOSITY_ARGS_XML='    <string>-lv</string><string>2</string>'
    fi
    export MODEL_EXTRA_ARGS_XML SPEC_TYPE_ARGS_XML LOG_VERBOSITY_ARGS_XML
    sed -e "s|__LLAMA_BIN__|$(xml_sed "$LLAMA_BIN")|g" \
        -e "s|__PYTHON__|$(xml_sed "$MCS_PY")|g" \
        -e "s|__RUN_LOG_HELPER__|$(xml_sed "$RUN_LOG_HELPER")|g" \
        -e "s|__DATA__|$(xml_sed "$MCS_DATA")|g" \
        -e "s|__MODEL__|$(xml_sed "$MODEL_FILE")|g" \
        -e "s|__MODEL_NAME__|$(xml_sed "$MODEL_NAME")|g" \
        -e "s|__HERMES_HOME__|$(xml_sed "$RUNTIME_HOME")|g" \
        "$REPO/deployment/launchagents/ai.mcs.llamaserver.plist" \
        | perl -ne 'BEGIN { $x = $ENV{MODEL_EXTRA_ARGS_XML} // ""; $t = $ENV{SPEC_TYPE_ARGS_XML} // ""; $v = $ENV{LOG_VERBOSITY_ARGS_XML} // "" }
            next if /^__SPEC_TYPE_ARGS__$/ && $t eq ""; next if /^__LOG_VERBOSITY_ARGS__$/ && $v eq "";
            s/^__SPEC_TYPE_ARGS__$/$t/; s/^__LOG_VERBOSITY_ARGS__$/$v/; s/^__MODEL_EXTRA_ARGS__$/$x/; print' \
        > "$LLAMA_PLIST.tmp"
    _changed=0
    if publish "$LLAMA_PLIST.tmp" "$LLAMA_PLIST"; then _changed=1; fi
}

# --repair-llm: a way out of an interrupted model comparison whose Qwen files are damaged as well.
# It writes nothing but those files; the record stays for llm_switch.py recover, which starts Qwen.
if [ "$REPAIR_LLM" -eq 1 ]; then
    say "Qwen のモデルと起動設定の修復（AI サーバーの起動・停止はしません）"
    [ "$OS" = Darwin ] || die "--repair-llm は macOS 専用です"
    _repair_record="$HOME/.mcs-llm-switch/restore.json"
    [ -f "$_repair_record" ] && [ ! -L "$_repair_record" ] && [ -r "$_repair_record" ] \
        || die "復旧の記録を読み取れる通常のファイルとして確認できません。記録を残して担当者に確認してください"
    if [ -f "$HERMES_LLAMA_PLIST" ] || grep -qF ai.hermes.llamacpp "$_repair_record" 2>/dev/null; then
        die "Hermes 管理の AI（ai.hermes.llamacpp）は、このコマンドでは直せません。Hermes 側で $HERMES_LLAMA_PLIST とモデルを直してください"
    elif [ "$?" -ne 1 ]; then
        die "復旧の記録を読み取れません。記録を残して担当者に確認してください"
    fi
    py_ok "$VENV_PY" 14 15 || die "MCS の実行環境の Python を使えないため、起動設定を作れません。$(venv_unusable_hint)"
    MCS_PY="$VENV_PY"
    RUN_LOG_HELPER="$("$MCS_PY" -I "$REPO/mcs/ops/run_log_install.py" --helper-path \
        "$MCS_ROOT" "$REPO" "$RECOVERY_DIR" --require-installed)" \
        || die "ログ処理の配置を確認できないため、起動設定を作れません。担当者に確認してください"
    printf '  対象: %s（別のモデルを直す場合は MCS_LOCAL_MODEL で指定）\n' "$MODEL_NAME"
    prepare_llama_files
    if [ "$_changed" -eq 1 ]; then ok "起動設定を直しました: $LLAMA_PLIST"
    else skip "起動設定に変更はありません: $LLAMA_PLIST"; fi
    printf '\n復旧の記録は残しています。続けて次を実行し、Qwen で再開してください（理由は書き換えてください）:\n  %s %s recover --use-qwen --confirm-human --reason %s\n' \
        "$(shell_quote "$MCS_PY")" "$(shell_quote "$REPO/mcs/llm/transport/llm_switch.py")" "$(shell_quote "理由")"
    exit 0
fi

# Best-effort stage journal for interruption reporting; never stops the install.
# All values are fixed literals or validated modes — nothing user-supplied is
# interpolated, so the JSON stays well-formed without an escaper.
# Fresh installs verify an exact data-dir inventory inside bootstrap-fresh;
# the journal stays out of data/ until that check has passed.
_install_progress_hold=""
if [ "$_fresh_authorized" = 1 ]; then _install_progress_hold=1; fi
_install_progress() {  # <stage-id> <running|complete>
    # The in-memory stage survives a held or failed journal write, so the
    # install.sh EXIT trap can still name this run's last stage.
    _ip_cur_stage="$1"
    _ip_cur_status="$2"
    _ip_inv=install
    [ -z "${MCS_UPDATE_REINSTALL:-}" ] || _ip_inv=update
    [ -z "$_install_progress_hold" ] || return 0
    # mv would move the tmp *into* a directory or replace a symlink; the
    # optional journal only ever replaces a regular file it wrote before.
    if [ -e "$MCS_DATA/install_progress.json" ] || [ -L "$MCS_DATA/install_progress.json" ]; then
        [ -f "$MCS_DATA/install_progress.json" ] && [ ! -L "$MCS_DATA/install_progress.json" ] || return 0
    fi
    mkdir -p "$MCS_DATA" 2>/dev/null || return 0
    _ip_tmp="$(mktemp "$MCS_DATA/.install-progress.XXXXXXXX" 2>/dev/null)" || return 0
    if printf '{"version":1,"status":"%s","stage":"%s","runtime_mode":"%s","invocation":"%s","run_id":"%s","updated_at":%s}\n' \
            "$_ip_cur_status" "$_ip_cur_stage" "$RUNTIME_MODE" "$_ip_inv" "${INSTALL_PROGRESS_RUN:-unknown}" "$(date +%s 2>/dev/null || echo 0)" \
            > "$_ip_tmp" 2>/dev/null \
            && mv -f "$_ip_tmp" "$MCS_DATA/install_progress.json" 2>/dev/null; then
        return 0
    fi
    rm -f "$_ip_tmp" 2>/dev/null || :
    return 0
}

# ---------------------------------------------------------------- 1. brew
say "$(_install_stage_label brew)"
_install_progress brew running
if [ "$SKIP_BREW" -eq 1 ]; then
    skip "--no-brew のため省略します。git・Python・uv・llama.cpp・Chrome は別途導入済みである必要があります"
    sum "1/6 基本ソフト:     省略（--no-brew）"
elif ! command -v brew >/dev/null 2>&1; then
    die "Homebrew が見つかりません。先に次のコマンドで導入してください:
  $BREW_INSTALL
導入済みならPATHに反映されていません。インストーラの Next steps に表示された shellenv コマンドを実行してください。
その後 install.sh を再実行してください（基本ソフトを別途管理する場合は --no-brew）"
else
    _new=""
    for pkg in git python@3.14 uv llama.cpp; do
        if brew list --versions "$pkg" >/dev/null 2>&1; then
            if [ "$pkg" = llama.cpp ] && model_profile_is_qwen4 "$MODEL_PROFILE" \
                    && ! llama_qwen4_ready "$(brew --prefix)/bin/llama-server"; then
                printf '  更新中: %s（Qwen4 対応版）\n' "$pkg"
                (umask 022; brew upgrade "$pkg")
                _new="$_new $pkg"
            else
                skip "$pkg は導入済みです"
            fi
        else
            printf '  導入中: %s\n' "$pkg"
            (umask 022; brew install "$pkg")
            _new="$_new $pkg"
        fi
    done
    printf '  MCSログイン用のGoogle Chromeを確認します。薬局のアカウントは初期設定で登録します。\n'
    if [ "$OS" != Darwin ]; then
        skip "macOS ではないため Chrome の導入を省略します。Chrome／Chromium を別途導入してください"
    elif brew list --cask --versions google-chrome >/dev/null 2>&1 \
            || [ -x "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" ]; then
        skip "Google Chrome は導入済みです"
    else
        printf '  導入中: %s\n' "google-chrome (cask)"
        (umask 022; brew install --cask google-chrome)
        _new="$_new google-chrome"
    fi
    # This prepares the app only. The administrator opts into HTTPS later in setup.
    if [ "$WITH_TAILSCALE" -eq 0 ]; then :
    elif [ "$OS" != Darwin ]; then
        skip "macOS ではないため Tailscale の導入を省略します。Tailscale を別途導入してください"
    elif tailscale_installed; then
        skip "Tailscale は導入済みです"
    else
        printf '  固定URL用にTailscaleをインストールしています。サインインは初期設定で行います。\n'
        printf '  このMacの管理者パスワードを求められたら入力してください。\n'
        # The cask installs a system package through sudo, which asks only at a terminal.
        (umask 022; brew install --cask tailscale-app) || \
            die "Tailscaleをインストールできませんでした。上のHomebrewのエラーを確認してください。管理者パスワードを入力できない実行方法（AIエージェントなど）では、本人がターミナルで brew install --cask tailscale-app を実行してから、同じ導入コマンドをもう一度実行してください。固定URLを後回しにする場合は --with-tailscale を外し、--without-tailscale を付けてください"
        _new="$_new tailscale-app"
    fi
    if [ -n "$_new" ]; then sum "1/6 基本ソフト:     導入済み:$_new"
    else sum "1/6 基本ソフト:     すべて導入済みです"; fi
fi

# ----------------------------------------------------------- 2. hermes
say "$(_install_stage_label runtime)"
_install_progress runtime running
LOCKED_DEPENDENCIES=0
if [ -e "$REPO/deployment/sdc-release-lock.json" ] || [ -L "$REPO/deployment/sdc-release-lock.json" ]; then
    LOCKED_DEPENDENCIES=1
    LOCK_CHECK_PY="$(find_py)" || die "固定依存の確認には Python 3.14 が必要です。既存環境は保持しました"
    locked_dependencies() {
        "$1" -I -S -c 'import sys; sys.path[:0] = [sys.argv[1], sys.argv[1]+"/mcs"]; import _mcs_path; from release_dependency_lock import main; raise SystemExit(main(sys.argv[2:]))' \
            "$REPO" --repo "$REPO" --python "$VENV_PY" --venv "$VENV" \
            --mode "$RUNTIME_MODE" --host-source "$HERMES_DIR" ${2:+"$2"}
    }
    locked_dependencies "$LOCK_CHECK_PY" --check-only \
        || die "固定依存の入力を確認できません。既存 SDK と実行環境は保持しました"
fi
# A first install runs the same read-only inventory twice: before an unusable
# Hermes environment is replaced, and before the first config write. A rerun
# alone clears neither stop, so both name what the person can check.
# The process inventory matches command lines, so a shell line that chains
# install.sh with another MCS command is itself seen as a running MCS process.
FRESH_CONFLICT_HINT="以前の導入の常駐設定（~/Library/LaunchAgents の ai.mcs.*・local.mcs-*・org.mcs.recovery と launchctl list）、Hermes の定期ジョブ（hermes cron list --all）、実行中の MCS の処理（ps）を確認してください。install.sh と同じコマンド行に MCS のコマンド（mcs_standalone・mcs/ops/ を含むものなど）をつなげると、それも実行中の処理として検出されます。その場合は install.sh だけを単独で実行してください。"
# The inventory names no cause on stdout, so list every reason this mode can meet.
fresh_unknown_hint() {
    printf '%s' "実行中の処理と常駐サービスの一覧（ps・launchctl list）を取得できないときに起きます。"
    if [ "$RUNTIME_MODE" = standalone ] && { [ -e "$HERMES_HOME" ] || [ -L "$HERMES_HOME" ]; }; then
        printf '%s' "MCS単独接続では Hermes を使いませんが、Hermes のフォルダー（${HERMES_HOME}）が残っていて、その定期ジョブに MCS の登録が無いことを確認できないとき（hermes コマンドが見つからない・応答しない・profiles フォルダーにプロファイルがある）にも起きます。Hermes を使っていなければ、このフォルダーを別の場所へ移してください。使っている場合は hermes cron list --all が応答する状態にしてください。"
    elif [ "$RUNTIME_MODE" = hermes ]; then
        printf '%s' "Hermes の定期ジョブの一覧（hermes cron list --all）を取得できないとき、Hermes の profiles フォルダーにプロファイルがあるときにも起きます。"
    fi
}
if [ "$RUNTIME_MODE" = standalone ]; then
    mkdir -p "$RUNTIME_HOME"
    if ! py_ok "$VENV_PY" 14 15; then
        PYBIN="$(find_py)" || die "Python 3.14 が必要です。brew install python@3.14 で導入してください"
        require_app_sqlite "$PYBIN"
        preserve_old_venv
        if command -v uv >/dev/null 2>&1; then
            uv venv --python "$PYBIN" "$VENV"
        else
            "$PYBIN" -m venv "$VENV"
        fi
        : > "$PIP_MARK"
    fi
    require_app_sqlite "$VENV_PY"
    REQUIREMENTS="$REPO/deployment/requirements-standalone.txt"
    [ -f "$REQUIREMENTS" ] || die "独立接続の依存一覧がありません。deployment/requirements-standalone.txt を確認してください"
    # The same pins with the sha256 of every published file: a download with other bytes is refused.
    REQUIREMENTS_LOCK="$REPO/deployment/requirements-standalone.lock"
    [ -f "$REQUIREMENTS_LOCK" ] || die "独立接続の依存一覧（ハッシュ付き）がありません。deployment/requirements-standalone.lock を確認してください"
    standalone_sdk_ok() {
        "$VENV_PY" -I -B -c '
# mcs-standalone-sdk-probe
import sys
sys.path.insert(0, sys.argv[1])
from mcs_standalone.__main__ import _sdk_problem
raise SystemExit(1 if _sdk_problem() else 0)
' "$REPO"
    }
    if [ "$LOCKED_DEPENDENCIES" -eq 1 ]; then
        locked_dependencies "$VENV_PY" || die "固定依存の導入が未完了です。記録を削除せず確認してください"
        rm -f "$PIP_MARK"
    # Both the pins and the hashed list they were installed from are recorded:
    # a release that changes only the lock is installed from it again.
    elif [ -f "$PIP_MARK" ] || ! cmp -s "$REQUIREMENTS" "$VENV/.mcs-connector-requirements" \
            || ! cmp -s "$REQUIREMENTS_LOCK" "$VENV/.mcs-connector-requirements.lock" || ! standalone_sdk_ok; then
        : > "$PIP_MARK"
        if command -v uv >/dev/null 2>&1; then
            uv pip install --python "$VENV_PY" -r "$REQUIREMENTS_LOCK" --require-hashes
        else
            "$VENV_PY" -m pip install -r "$REQUIREMENTS_LOCK" --require-hashes
        fi
        standalone_sdk_ok || die "独立接続 SDK の固定版を確認できません。導入途中の記録を保持して停止しました"
        cp "$REQUIREMENTS" "$VENV/.mcs-connector-requirements.tmp"
        mv -f "$VENV/.mcs-connector-requirements.tmp" "$VENV/.mcs-connector-requirements"
        cp "$REQUIREMENTS_LOCK" "$VENV/.mcs-connector-requirements.lock.tmp"
        mv -f "$VENV/.mcs-connector-requirements.lock.tmp" "$VENV/.mcs-connector-requirements.lock"
        rm -f "$PIP_MARK"
    fi
    py_ok "$VENV_PY" 14 15 || die "導入後の独立接続用 Python を実行できません。上のエラーを確認してください"
    MCS_PY="$VENV_PY"
    sum "2/6 実行環境:  独立した Python 環境と公式接続 SDK を導入"
else
command -v uv >/dev/null 2>&1 \
    || die "Hermes の安全な依存設定を使うため uv が必要です。brew install uv を実行し、install.sh を再実行してください"
mkdir -p "$HERMES_HOME"
# An empty target directory carries no user content; remove only that exact
# empty directory so the pinned clone can use it. Anything inside makes the
# existing-owner check below stop the install instead.
if [ -d "$HERMES_DIR" ] && [ ! -L "$HERMES_DIR" ] && [ -z "$(ls -A "$HERMES_DIR" 2>/dev/null)" ]; then
    rmdir "$HERMES_DIR" || die "$HERMES_DIR を空のフォルダーとして確認できません。内容を確認してから install.sh を再実行してください"
fi
# checkout: a fresh clone is bracketed by CLONE_MARK, so an interrupted
# clone/checkout is redone on re-run instead of being accepted unpinned.
# An existing checkout without the marker is someone's — never rewritten.
if [ -f "$CLONE_MARK" ] || [ ! -e "$HERMES_DIR" ]; then
    command -v git >/dev/null 2>&1 \
        || die "Hermes の導入には git が必要です。brew install git または xcode-select --install を実行後、install.sh を再実行してください"
    : > "$CLONE_MARK"
    rm -rf "$HERMES_DIR"   # only ever our own interrupted clone (marker)
    printf '  ソース取得: %s @%s → %s\n' "$HERMES_REPO" "$HERMES_PIN" "$HERMES_DIR"
    if ! git clone --filter=blob:none "$HERMES_REPO" "$HERMES_DIR"; then
        rm -rf "$HERMES_DIR"
        git clone "$HERMES_REPO" "$HERMES_DIR" \
            || die "$HERMES_REPO の取得に失敗しました。github.com への接続を確認し install.sh を再実行してください"
    fi
    if ! git -C "$HERMES_DIR" checkout -q --detach "$HERMES_PIN"; then
        # Full clones may omit commits reachable only through non-branch refs.
        if ! git -C "$HERMES_DIR" fetch -q origin "$HERMES_PIN" \
            || ! git -C "$HERMES_DIR" checkout -q --detach "$HERMES_PIN"; then
            die "$HERMES_REPO の固定版 $HERMES_PIN を取得できません。通信と指定版の公開状況を確認してください。Python 環境の作成は開始していません"
        fi
    fi
fi
[ -e "$HERMES_DIR/.git" ] \
    || die "$HERMES_DIR は存在しますが Git で取得したフォルダではありません。退避（mv $(shell_quote "$HERMES_DIR") $(shell_quote "$HERMES_DIR.bak")）後、install.sh を再実行してください"
HEAD_SHA="$(git -C "$HERMES_DIR" rev-parse HEAD)" \
    || die "$HERMES_DIR の現在の版（HEAD）を読み取れません。修復または退避して install.sh を再実行してください"
_runtime_backup=""
if [ -n "${MCS_UPDATE_RUN_LOCK_FD:-}" ] || [ -n "${MCS_UPDATE_RUNTIME_BACKUP:-}" ]; then
    _checkout_flags="$(git -C "$HERMES_DIR" ls-files -v)" \
        || die "Python 移行: $HERMES_DIR の追跡設定を確認できません。既存ソースと環境は保持しました"
    if [ -n "$_checkout_flags" ] && printf '%s\n' "$_checkout_flags" | grep -qv '^H '; then
        die "Python 移行: $HERMES_DIR に変更の確認を省略する Git 設定があります。設定と手編集を確認してください。既存ソースと環境は保持しました"
    fi
fi
if [ -f "$CLONE_MARK" ]; then
    [ "$HEAD_SHA" = "$HERMES_PIN" ] \
        || die "取得した版 $HEAD_SHA は指定版 $HERMES_PIN と一致しません。install.sh を再実行してください"
    rm -f "$CLONE_MARK"
    ok "Hermes の固定版 $HERMES_PIN を取得しました"
    _ck="固定版 $HERMES_PIN を取得"
elif [ -n "${MCS_UPDATE_KEEP_HERMES_CHECKOUT:-}" ] \
        && { [ -n "${MCS_UPDATE_RUN_LOCK_FD:-}" ] || [ -n "${MCS_UPDATE_RUNTIME_BACKUP:-}" ]; }; then
    # Operator-confirmed (mcs_upgrade --keep-hermes-checkout): keep this exact,
    # clean checkout that already declares Python 3.14 support; never move it.
    [ "$HEAD_SHA" = "$MCS_UPDATE_KEEP_HERMES_CHECKOUT" ] \
        || die "Python 移行: $HERMES_DIR の版 $HEAD_SHA が確認済みの $MCS_UPDATE_KEEP_HERMES_CHECKOUT と一致しません。既存ソースと環境は保持しました"
    _checkout_status="$(git -C "$HERMES_DIR" status --porcelain --untracked-files=no)" \
        || die "Python 移行: $HERMES_DIR の変更状態を確認できません。既存ソースと環境は保持しました"
    [ -z "$_checkout_status" ] \
        || die "Python 移行: $HERMES_DIR にコミットされていない変更があります。既存ソースと環境は保持しました"
    hermes_admits_314 \
        || die "Python 移行: $HERMES_DIR は Python 3.14 対応を宣言していません。既存ソースと環境は保持しました"
    migration_path >/dev/null \
        || die "Python 移行のロックまたはバックアップが不正です。既存ソースと環境は保持しました"
    ok "Python 3.14 への移行に、確認済みの Hermes $HEAD_SHA を保持します"
    _ck="確認済みの版 $HEAD_SHA を保持"
elif [ -n "${MCS_UPDATE_RUN_LOCK_FD:-}" ] || [ -n "${MCS_UPDATE_RUNTIME_BACKUP:-}" ]; then
    # Re-check even at the target pin: a crash may precede the venv move,
    # and the checkout may have been edited before this retry.
    _branch_status=0
    git -C "$HERMES_DIR" symbolic-ref -q HEAD >/dev/null 2>&1 || _branch_status=$?
    case "$_branch_status" in 0|1) ;; *)
        die "Python 移行: $HERMES_DIR のブランチ状態を確認できません。既存ソースと環境は保持しました" ;;
    esac
    _checkout_status="$(git -C "$HERMES_DIR" status --porcelain --untracked-files=no)" \
        || die "Python 移行: $HERMES_DIR の変更状態を確認できません。既存ソースと環境は保持しました"
    if [ "$_branch_status" -eq 0 ] || [ -n "$_checkout_status" ]; then
        die "Python 移行: $HERMES_DIR はブランチ上にあるか未コミットの変更があります。既存ソースと環境は保持しました"
    fi
    _runtime_backup="$(migration_path)" \
        || die "Python 移行のロックまたはバックアップが不正です。既存ソースと環境は保持しました"
    if [ "$HEAD_SHA" = "$HERMES_PIN" ]; then
        skip "Hermes は固定版 $HERMES_PIN を取得済みです"
        _ck="取得済みの固定版を保持"
    else
        # Update only a recognized, clean, detached old pin. Its complete
        # dependency environment is backed up even if Python is already 3.14.
        case " $HERMES_PREVIOUS_PINS " in *" $HEAD_SHA "*) ;; *)
            die "Python 移行: $HERMES_DIR は未検証の版 $HEAD_SHA です。$HERMES_PIN への変更を確認・実施してから再実行してください。既存環境は保持しました" ;;
        esac
        migration_backup >/dev/null \
            || die "Python 移行のロックまたはバックアップが不正です。既存ソースと環境は保持しました"
        if ! git -C "$HERMES_DIR" fetch -q "$HERMES_REPO" "$HERMES_PIN" \
            || ! git -C "$HERMES_DIR" checkout -q --detach "$HERMES_PIN"; then
            die "Python 移行: $HERMES_DIR を $HERMES_PIN に変更できません。既存環境は保持しました"
        fi
        [ "$(git -C "$HERMES_DIR" rev-parse HEAD)" = "$HERMES_PIN" ] \
            || die "Python 移行: 変更後も $HERMES_DIR が指定版 $HERMES_PIN と一致しません"
        ok "Hermes を $HEAD_SHA から $HERMES_PIN へ変更しました"
        _ck="旧固定版から $HERMES_PIN へ変更"
    fi
elif [ "$HEAD_SHA" = "$HERMES_PIN" ]; then
    skip "Hermes は固定版 $HERMES_PIN を取得済みです"
    _ck="取得済みの固定版を保持"
else
    warn "$HERMES_DIR は $HEAD_SHA です（指定固定版 $HERMES_PIN とは異なります）"
    warn "  取得済みソースを保持します。版の変更は更新手順に従ってください"
    _ck="取得済みの $HEAD_SHA を保持（検証済み固定版とは異なります）"
fi

# venv: converge on re-run — a venv without a usable python is rebuilt,
# and PIP_MARK brackets the package install so a failed one is retried.
# On a first install, replacing a broken pre-existing venv requires the same
# read-only worker/registration inventory as the first config write. Only a
# venv carrying this installer's random resume token skips that inventory.
venv_install_mark_valid() {
    [ -f "$VENV_INSTALL_MARK" ] && [ ! -L "$VENV_INSTALL_MARK" ] || return 1
    _vmi_info="$(_lock_info "$VENV_INSTALL_MARK")" || return 1
    IFS=' ' read -r _vmi_dev _vmi_ino _vmi_uid _vmi_mode _vmi_links <<EOF
$_vmi_info
EOF
    [ "$_vmi_info" = "$_vmi_dev $_vmi_ino $_vmi_uid $_vmi_mode $_vmi_links" ] \
        && [ "$_vmi_uid" = "$(/usr/bin/id -u)" ] && [ "$_vmi_mode" = 600 ] && [ "$_vmi_links" = 1 ] || return 1
    "$1" -I "$REPO/mcs/ops/install_venv_mark.py" matches "$VENV_INSTALL_MARK" "$VENV"
}
venv_install_mark_begin() {
    [ ! -e "$VENV_INSTALL_MARK" ] && [ ! -L "$VENV_INSTALL_MARK" ] || return 1
    "$1" -I "$REPO/mcs/ops/install_venv_mark.py" begin "$VENV_INSTALL_MARK"
}
if [ "$_fresh_authorized" -eq 1 ] && { [ -e "$VENV" ] || [ -L "$VENV" ]; } \
        && ! py_ok "$VENV_PY" 14 15; then
    _venv_check_py="$(find_py || command -v python3 || true)"
    [ -n "$_venv_check_py" ] \
        || die "既存の Hermes 実行環境を確認する Python がありません。環境は保持しました。brew install python@3.14 を実行して再実行してください"
    if [ -e "$VENV_INSTALL_MARK" ] || [ -L "$VENV_INSTALL_MARK" ]; then
        venv_install_mark_valid "$_venv_check_py" \
            || die "Hermes 実行環境の再開記録と既存環境が一致しません。環境は保持しています。記録を削除せず担当者に確認してください"
    else
        if _venv_precheck_outcome="$(MCS_FRESH_RUNTIME_MODE="$RUNTIME_MODE" \
                MCS_FRESH_HERMES_HOME="$HERMES_HOME" MCS_FRESH_HERMES_EXE="$VENV_HERMES" \
                "$_venv_check_py" -B "$REPO/mcs/ops/install_options.py" fresh-precheck)"; then
            :
        else
            _venv_precheck_outcome="unknown"
        fi
        case "$_venv_precheck_outcome" in
            clear) ;;
            conflict)
                die "既存の MCS の処理または登録を検出しました。既存の Hermes 実行環境は保持しています。${FRESH_CONFLICT_HINT}競合を解消してから、同じ引数（--mode を含む）で install.sh を再実行してください" ;;
            *)
                # Without the checkout stage 2 fetches the pinned Hermes again, and the later inventory asks that one.
                die "既存の Hermes 実行環境を確認できないため、処理や登録との競合の有無を確認できません。環境は保持しています。$(fresh_unknown_hint)この Hermes を使っていない場合は、$HERMES_DIR を別の場所へ移すと、再実行のときに固定版を取得し直します。原因を解消してから、同じ引数（--mode を含む）で install.sh を再実行してください" ;;
        esac
    fi
fi
if [ ! -e "$VENV" ] && [ ! -L "$VENV" ] && { [ -e "$VENV_INSTALL_MARK" ] || [ -L "$VENV_INSTALL_MARK" ]; }; then
    rm -f "$VENV_INSTALL_MARK" \
        || die "Hermes 実行環境の再開記録を整理できません。既存環境は保持しました"
fi
if replacing_hermes_venv "$_runtime_backup" || ! py_ok "$VENV_PY" 14 15; then
    PYBIN="$(find_py)" \
        || die "Hermes には Python 3.14 が必要です（3.15以降は対象外）。brew install python@3.14 を実行して install.sh を再実行してください"
    require_app_sqlite "$PYBIN"
    if { [ -e "$VENV" ] || [ -L "$VENV" ]; } \
            && [ -z "${MCS_UPDATE_RUN_LOCK_FD:-}" ] && [ -z "${MCS_UPDATE_RUNTIME_BACKUP:-}" ]; then
        # Moving or replacing an existing environment is only allowed for a
        # checkout whose requires-python admits 3.14; a first-time creation
        # destroys nothing and uses the pinned clone as is. The updater's
        # migration path already proved compatibility of its target above.
        hermes_admits_314 \
            || die "$HERMES_DIR は Python 3.14 対応を宣言していません。既存の実行環境は保持しました。Hermes を更新してから install.sh を再実行してください"
    fi
    _venv_install_token=""
    if [ "$_fresh_authorized" -eq 1 ]; then
        if [ -e "$VENV_INSTALL_MARK" ] || [ -L "$VENV_INSTALL_MARK" ]; then
            _venv_install_token="$("$PYBIN" -I "$REPO/mcs/ops/install_venv_mark.py" read "$VENV_INSTALL_MARK")" \
                || die "Hermes 実行環境の再開記録を読み取れません。既存環境は保持しました"
        else
            _venv_install_token="$(venv_install_mark_begin "$PYBIN")" \
                || die "Hermes 実行環境の再開記録を作成できません。既存環境は保持しました"
        fi
    fi
    if [ -e "$VENV" ]; then
        if py_ok "$VENV_PY" 14 15; then
            warn "$VENV の実行環境を退避して再作成します"
        else
            warn "$VENV の Python 3.14 が使用できないため環境を再作成します"
        fi
    fi
    preserve_old_venv
    _uv_venv_status=0
    uv venv --python "$PYBIN" "$VENV" || _uv_venv_status=$?
    if [ -n "$_venv_install_token" ] && [ -d "$VENV" ] && [ ! -L "$VENV" ]; then
        "$PYBIN" -I "$REPO/mcs/ops/install_venv_mark.py" token \
            "$VENV/.mcs-venv-install-token" "$_venv_install_token" \
            || die "Hermes 実行環境の再開記録を完成できません。環境は保持しました"
    fi
    [ "$_uv_venv_status" -eq 0 ] \
        || die "uv による Python 環境の作成に失敗しました。上のエラーを確認し install.sh を再実行してください"
    : > "$PIP_MARK"
    _venv="Python 環境を作成"
else
    _venv="Python 環境を保持"
fi
require_app_sqlite "$VENV_PY"
if [ "$LOCKED_DEPENDENCIES" -eq 1 ]; then
    locked_dependencies "$VENV_PY" || die "固定依存の導入が未完了です。記録を削除せず確認してください"
    rm -f "$PIP_MARK"
    _venv="$_venv, 固定依存を確認"
elif [ -f "$PIP_MARK" ] || [ ! -x "$VENV_HERMES" ]; then
    : > "$PIP_MARK"
    # Hermes's uv security overrides apply only when its project is selected.
    (cd "$HERMES_DIR" && uv pip install --python "$VENV_PY" -e ".[messaging]") \
        || die "$VENV への Hermes 導入に失敗しました。上のエラー（通信・コンパイラ等）を解消し install.sh を再実行してください。失敗した導入を再試行します"
    rm -f "$PIP_MARK"
    _venv="$_venv, Hermes を導入"
fi
# this interpreter is what stage 5 bakes into every plist/wrapper
py_ok "$VENV_PY" 14 15 \
    || die "$VENV_PY がないか Python 3.14 ではありません。$VENV の内容を確認・退避してから install.sh を再実行してください"
[ -x "$VENV_HERMES" ] \
    || die "導入後も $VENV_HERMES がありません。$VENV の内容を確認・退避してから install.sh を再実行してください"
rm -f "$VENV_INSTALL_MARK" "$VENV/.mcs-venv-install-token"
ok "Hermes 用 Python 環境: $VENV_PY"
MCS_PY="$VENV_PY"
hermes_cli() { (unset PYTHONPATH PYTHONHOME; exec "$VENV_HERMES" "$@"); }
# A new Hermes home spends its first command on one-time preparation (bundled
# skills, default tools) that can take minutes. Finish it here, unbounded, so
# the later bounded schedule inventory sees a Hermes that answers in time.
if [ "$_fresh_authorized" -eq 1 ]; then
    printf '  Hermes の初回準備を確認しています（数分かかることがあります）\n'
    hermes_cli cron list --all </dev/null >/dev/null 2>&1 \
        || warn "Hermes の初回準備を確認できませんでした。このまま導入を続けます"
fi


# shim: published by rename, so an existing symlink is replaced rather
# than written through (which would overwrite its target)
mkdir -p "$HERMES_BIN_DIR"
SHIM_BODY="$(printf '#!/usr/bin/env bash\nunset PYTHONPATH\nunset PYTHONHOME\nexec %s "$@"' \
    "$(shell_quote "$VENV_HERMES")")"
_shim=replace
if [ -f "$SHIM" ] && [ ! -L "$SHIM" ]; then
    if [ "$(cat "$SHIM")" = "$SHIM_BODY" ]; then _shim=keep
    elif ! { grep -q 'unset PYTHONHOME' "$SHIM" && grep -qF "$VENV_HERMES" "$SHIM"; }; then
        _shim=foreign
    fi
elif [ -L "$SHIM" ] && [ -e "$SHIM" ] \
        && [ "$(link_target "$SHIM")" != "$(physpath "$VENV_HERMES")" ]; then
    _shim=foreign
elif [ -e "$SHIM" ] && [ ! -L "$SHIM" ]; then
    _shim=foreign
fi
case "$_shim" in
    keep) skip "起動コマンド $SHIM は最新です"; _shimsum="起動コマンドを保持" ;;
    foreign)
        warn "$SHIM は MCS の起動コマンドではないため保持します。hermes コマンドが $VENV_HERMES を実行することを確認してください"
        _shimsum="起動コマンドを作成せず保持（$SHIM は別の用途で使用中）" ;;
    replace)
        printf '%s\n' "$SHIM_BODY" > "$SHIM.tmp.$$"
        chmod 700 "$SHIM.tmp.$$"
        mv -f "$SHIM.tmp.$$" "$SHIM"
        ok "起動コマンド: $SHIM -> $VENV_HERMES"
        _shimsum="起動コマンドを作成" ;;
esac
case ":$PATH:" in
    *":$HERMES_BIN_DIR:"*) ;;
    *) warn "$HERMES_BIN_DIR が PATH にありません。hermes を使えるようシェルの設定で PATH に追加してください" ;;
esac
sum "2/6 Hermes:   $_ck; $_venv; $_shimsum"
fi

# A fresh install must fail before the first config write when an existing
# MCS worker or registration is present, and equally when that cannot be
# confirmed: either way the trap is a config written over foreign state that
# no rerun can escape. The bootstrap re-checks everything under the locks;
# this read-only inventory only decides whether the install may start at all.
# Hermes mode reaches this point after the one-time preparation above, so the
# bounded schedule inventory sees a Hermes that answers in time.
if [ "$_fresh_authorized" -eq 1 ]; then
    printf '  既存の処理や登録との競合を確認しています\n'
    if _fresh_precheck_outcome="$(MCS_FRESH_RUNTIME_MODE="$RUNTIME_MODE" \
            MCS_FRESH_HERMES_HOME="$HERMES_HOME" MCS_FRESH_HERMES_EXE="$VENV_HERMES" \
            "$MCS_PY" -B "$REPO/mcs/ops/install_options.py" fresh-precheck)"; then
        :
    else
        _fresh_precheck_outcome="unknown"
    fi
    case "$_fresh_precheck_outcome" in
        clear)
            ok "既存の処理や登録との競合はありません" ;;
        conflict)
            die "既存の MCS の処理または登録を検出しました。設定は作成していません。${FRESH_CONFLICT_HINT}競合を解消してから、同じ引数（--mode を含む）で install.sh を再実行してください" ;;
        *)
            die "既存の処理や登録との競合の有無を確認できません。設定は作成していません。$(fresh_unknown_hint)原因を解消してから、同じ引数（--mode を含む）で install.sh を再実行してください" ;;
    esac
fi

# Publish a pinned lifecycle entrypoint for both runtimes. A foreign command
# is never overwritten; an MCS shim from another checkout needs --force-repo.
MCS_BODY="$(printf '#!/bin/sh\n# MCS lifecycle launcher\nunset PYTHONPATH PYTHONHOME\nexport MCS_LIFECYCLE_PINNED=1\nexec %s %s "$@"' \
    "$(shell_quote "$MCS_PY")" "$(shell_quote "$REPO/mcs/ops/mcs_cli.py")")"
case "$(mcs_shim_conflict)" in
    foreign) die "$MCS_SHIM は MCS の起動コマンドではないため変更しません" ;;
    other) [ "$FORCE_REPO" -eq 1 ] || die "$MCS_SHIM は別のフォルダを参照しています。切り替える場合は --force-repo を指定してください" ;;
esac
mkdir -p "$HERMES_BIN_DIR"
printf '%s\n' "$MCS_BODY" > "$MCS_SHIM.tmp.$$"
chmod 700 "$MCS_SHIM.tmp.$$"
publish "$MCS_SHIM.tmp.$$" "$MCS_SHIM" || :
sum "起動コマンド: ${MCS_SHIM}（Python: ${MCS_PY}）"
case ":$PATH:" in
    *":$HERMES_BIN_DIR:"*) ;;
    *) warn "$HERMES_BIN_DIR が PATH にありません。mcs を使えるようシェルの設定で PATH に追加してください" ;;
esac

# Verify the desired target before even the first private config write.
if recovery_wanted; then
    RECOVERY_PYTHON="$(recovery_runtime_ok "$MCS_PY")" \
        || die "復旧用 Python の安全性を確認できません。設定は保存していません。上に表示された理由を確認してください。別の Python を使う場合は --recovery-python <絶対パス> を指定して再実行できます"
fi
# Make the private hold durable before an initial config can be published.
if [ "$_fresh_authorized" -eq 1 ]; then
    "$MCS_PY" -B "$REPO/mcs/ops/install_options.py" fresh-sync "$MCS_ROOT/config.json" \
        "$MCS_DATA/install_options.json" - "$MCS_INSTALL_UPDATE_LOCK_FD" \
        || die "初回導入の記録を確認できません。設定と記録を保持してください"
fi
# Create the initial local config, or persist explicitly selected settings.
_verify_root_alias || die "設定フォルダーのリンクが変更されました。記録を保持してください"
INSTALL_LOCAL_MODEL=""
if [ "$SKIP_LLM" -eq 0 ] && [ "$OS" = Darwin ] && [ ! -f "$HERMES_LLAMA_PLIST" ]; then
    if ! { llm_serving && [ ! -f "$LLAMA_PLIST" ] && ! loaded ai.mcs.llamaserver; }; then
        INSTALL_LOCAL_MODEL="$MODEL_NAME"
    fi
fi
CONFIG_CREATION_PROOF=""
if [ -n "$_split_runtime_token" ]; then
    case "$_split_runtime_token" in
        split-edit:*)
            # The decision stage proved the requested runtime values differ.
            # Commit them through the verified publication path before any
            # service or model step reads the new mode from the settings.
            _runtime_applied=$("$MCS_PY" -B "$REPO/mcs/ops/install_options.py" runtime-edit-apply \
                "$MCS_ROOT/config.json" "$MCS_DATA/install_options.json" "$_split_runtime_token" \
                "$CONFIG_BASE" "$RUNTIME_EXPLICIT" "$RUNTIME_MODE" "$RECOVERY_OPTION") \
                || die "接続方法の設定変更を完了できませんでした。設定と記録の現在の状態を確認してください"
            IFS=' ' read -r CONFIG_BASE _split_runtime_token <<EOF
$_runtime_applied
EOF
            [ "$_runtime_applied" = "$CONFIG_BASE $_split_runtime_token" ] || die "接続方法の変更結果を確認できません"
            case "$_split_runtime_token" in split:*) ;; *) die "接続方法の変更結果を確認できません" ;; esac
            if [ "$_runtime_switched" -eq 1 ]; then
                ok "設定の実行方法を ${RUNTIME_MODE} に切り替えました"
            else
                ok "接続方法の設定を更新しました"
            fi
            ;;
        *)
            verify_split_runtime
            ;;
    esac
elif [ "$CONFIG_ABSENT" -eq 1 ] || [ "$RUNTIME_EXPLICIT" -eq 1 ] || [ -n "$RECOVERY_OPTION" ]; then
    CONFIG_CREATION_PROOF=$(MCS_INSTALL_LOCAL_MODEL="$INSTALL_LOCAL_MODEL" MCS_INSTALL_LEGACY_UNINITIALIZED="$_legacy_uninitialized" MCS_INSTALL_RESUME_UNCONFIGURED="$RESUME_UNCONFIGURED" MCS_INSTALL_CONFIG_BASE="$CONFIG_BASE" "$MCS_PY" - "$REPO" "$RUNTIME_MODE" "$RECOVERY_OPTION" "$CONFIG_ABSENT" "$RUNTIME_EXPLICIT" "$RECOVERY_PYTHON" <<'PYMODE'
import hashlib, json, os, secrets, stat, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "mcs"))
import _mcs_path
import runtime_inspection
from mcs_util import CONF_PATH, CONFIG_MAX_BYTES, REPO, parse_config
from safe_io import atomic_write, create_exclusive, fdopen_owned

class UnsafeParent(ValueError):
    pass

if sys.argv[4] == "1":
    cfg = {}
    if sys.argv[5] == "1" or sys.argv[3]:
        cfg["runtime_mode"] = sys.argv[2]
    if sys.argv[3]:
        cfg["recovery_python"] = sys.argv[3]
    local_model = os.environ.get("MCS_INSTALL_LOCAL_MODEL", "")
    if local_model:
        cfg["local_llm"] = {"model": local_model}
    why = runtime_inspection.configured_recovery_problem(cfg, sys.argv[1], checkout=REPO)
    if why:
        raise SystemExit("復旧用 Python の設定に問題があります: " + why + "。設定は保存していません")
    path = Path(CONF_PATH)
    body = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    created = False
    created_identity = None
    winner_proof = None
    try:
        home_fd = os.open(path.parent.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            home_stat = os.fstat(home_fd)
            if home_stat.st_uid != os.getuid() or home_stat.st_mode & 0o022:
                raise UnsafeParent
            try:
                os.mkdir(path.parent.name, 0o700, dir_fd=home_fd)
            except FileExistsError:
                pass
            dir_fd = os.open(path.parent.name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=home_fd)
            try:
                def check_parent():
                    opened = os.fstat(dir_fd)
                    current = os.stat(path.parent.name, dir_fd=home_fd)
                    named = os.stat(path.parent)
                    if opened.st_uid != os.getuid() or opened.st_mode & 0o022:
                        raise UnsafeParent
                    if ((opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                            or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)):
                        raise ValueError

                def check_legacy():
                    if os.environ.get("MCS_INSTALL_LEGACY_UNINITIALIZED") == "1":
                        import install_options
                        install_options.require_uninitialized_legacy(
                            CONF_PATH, str(Path(CONF_PATH).parent / "data" / "install_options.json"),
                            os.environ["MCS_INSTALL_UPDATE_LOCK_FD"], allow_config=True)

                check_parent()
                check_legacy()
                staging = ".alias-" + secrets.token_hex(16) + ".tmp"
                fd = create_exclusive(staging, dir_fd=dir_fd)
                try:
                    with fdopen_owned(fd, "wb") as stream:
                        stream.write(body)
                        stream.flush()
                        os.fsync(stream.fileno())
                        created_info = os.fstat(stream.fileno())
                        created_identity = (created_info.st_dev, created_info.st_ino)
                    check_parent()
                    check_legacy()
                    try:
                        os.link(staging, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                                follow_symlinks=False)
                        created = True
                        os.fsync(dir_fd)
                    except FileExistsError:
                        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                     dir_fd=dir_fd)
                        with fdopen_owned(fd, "rb") as stream:
                            opened = os.fstat(stream.fileno())
                            if not stat.S_ISREG(opened.st_mode) or opened.st_size > CONFIG_MAX_BYTES:
                                raise ValueError
                            raw = stream.read(CONFIG_MAX_BYTES + 1)
                            closed = os.fstat(stream.fileno())
                        current = os.stat(path.name, dir_fd=dir_fd, follow_symlinks=False)
                        check_parent()
                        identity = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_nlink, s.st_size,
                                              s.st_mtime_ns, s.st_ctime_ns)
                        if (len(raw) > CONFIG_MAX_BYTES or not stat.S_ISREG(current.st_mode)
                                or opened.st_uid != os.getuid() or stat.S_IMODE(opened.st_mode) != 0o600
                                or opened.st_nlink != 1 or identity(opened) != identity(closed)
                                or identity(closed) != identity(current)):
                            raise ValueError
                        winner = parse_config(raw)
                        winner_local = winner.get("local_llm") if isinstance(winner, dict) else None
                        winner_model = winner_local.get("model") if isinstance(winner_local, dict) else None
                        if (not isinstance(winner, dict) or winner.get("runtime_mode", "hermes") != sys.argv[2]
                                or sys.argv[3] and winner.get("recovery_python") != sys.argv[3]
                                or sys.argv[6] and runtime_inspection.recovery_python(winner) != sys.argv[6]
                                or local_model and winner_model != local_model):
                            raise ValueError
                        from mcs_config import validate_config
                        errors, _ = validate_config(winner)
                        if any(not error.startswith("必須の設定項目がありません: ") for error in errors):
                            raise ValueError
                        winner_proof = (identity(current), hashlib.sha256(raw).hexdigest())
                    check_parent()
                    check_legacy()
                finally:
                    os.unlink(staging, dir_fd=dir_fd)
                if created or winner_proof is not None:
                    fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
                    with fdopen_owned(fd, "rb") as stream:
                        before = os.fstat(stream.fileno())
                        raw = stream.read(CONFIG_MAX_BYTES + 1)
                        after = os.fstat(stream.fileno())
                    current = os.stat(path.name, dir_fd=dir_fd, follow_symlinks=False)
                    identity = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_nlink, s.st_size,
                                          s.st_mtime_ns, s.st_ctime_ns)
                    if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                            or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1
                            or created and (before.st_dev, before.st_ino) != created_identity
                            or identity(before) != identity(after) or identity(after) != identity(current)
                            or created and raw != body
                            or not created and (identity(current), hashlib.sha256(raw).hexdigest()) != winner_proof):
                        raise ValueError
                    check_parent()
                    print(json.dumps({"identity": identity(after), "sha256": hashlib.sha256(raw).hexdigest()}))
            finally:
                os.close(dir_fd)
        finally:
            os.close(home_fd)
    except UnsafeParent:
        raise SystemExit("ホームフォルダーまたは ~/.mcs の所有者が本人ではないか、本人以外に書き込みを許可しています。設定の改変を防ぐため作成を中止しました。所有者と権限を管理者に確認してください。既存設定は保持しています") from None
    except (OSError, ValueError, TypeError, RecursionError):
        raise SystemExit("初期設定ファイルの保存先または競合を確認できません。既存設定を保持したため、内容を確認してから再実行してください") from None
    raise SystemExit(0)

import config_edit
publication_started = False
try:
    with config_edit._edit_lock():
        config_edit._require_legacy_settings()
        raw, base = config_edit._snapshot()
        current = os.stat(CONF_PATH, follow_symlinks=False)
        token = ":".join(str(n) for n in base[0]) + ":" + base[1].hex()
        # Preserve the previous installer reader's ownership and size contract.
        if (current.st_uid != os.getuid() or config_edit._identity(current) != base[0]
                or len(raw) > 65536 or token != os.environ.get("MCS_INSTALL_CONFIG_BASE")):
            raise ValueError("config_changed")
        cfg = config_edit._parse(raw)
        if os.environ.get("MCS_INSTALL_RESUME_UNCONFIGURED") == "1" and cfg != {}:
            raise ValueError("config_changed")
        cfg["runtime_mode"] = sys.argv[2]
        if sys.argv[3]:
            cfg["recovery_python"] = sys.argv[3]
        if os.environ.get("MCS_INSTALL_RESUME_UNCONFIGURED") == "1":
            local_model = os.environ.get("MCS_INSTALL_LOCAL_MODEL", "")
            if local_model:
                cfg["local_llm"] = {"model": local_model}
        why = runtime_inspection.configured_recovery_problem(cfg, sys.argv[1], checkout=REPO)
        if why:
            raise SystemExit("復旧用 Python の設定に問題があります: " + why + "。設定は保存していません")
        body = json.dumps(cfg, ensure_ascii=False, indent=2, allow_nan=False)
        if len(body.encode("utf-8")) > 65536:
            raise ValueError("config_too_large")
        def write_checked(handle):
            handle.write(body)
            config_edit._require_legacy_settings()
            if config_edit._snapshot()[1] != base:
                raise config_edit.ConfigConflict("config_changed")
        publication_started = True
        atomic_write(CONF_PATH, write_checked, 0o600, makedirs=False)
except config_edit.ConfigConflict:
    raise SystemExit("設定が変更されたか、別の設定保存が進行中です。保存せず中止しました。設定を確認してから再実行してください") from None
except (OSError, ValueError, TypeError, RecursionError):
    if publication_started:
        raise SystemExit("設定の保存結果を確認できません。現在の設定を確認してから再実行してください") from None
    raise SystemExit("設定が変更されたか読み取れません。保存せず中止しました。設定を確認してから再実行してください") from None
PYMODE
) || die "初期設定を確認できません。既存の設定と記録を保持してください"
fi
if [ "$_fresh_authorized" -eq 1 ]; then
    _verify_root_alias || die "設定フォルダーのリンクが変更されました。記録を保持してください"
    [ -n "$CONFIG_CREATION_PROOF" ] \
        || die "初回導入の設定作成を確認できません。設定と記録を保持し、担当者に確認してください"
    MCS_FRESH_RUNTIME_MODE="$RUNTIME_MODE" MCS_FRESH_HERMES_HOME="$HERMES_HOME" MCS_FRESH_HERMES_EXE="$VENV_HERMES" \
        "$MCS_PY" "$REPO/mcs/ops/install_options.py" bootstrap-fresh "$MCS_ROOT/config.json" \
        "$MCS_DATA/install_options.json" "$CONFIG_CREATION_PROOF" "$_fresh_data_info" "$MCS_INSTALL_UPDATE_LOCK_FD" \
        || die "初回導入の安全性を確認できません。設定と保留記録を保持し、担当者に確認してください"
fi
_install_progress_hold=""
# The OCR model cache lives in data/; a fresh install fetches it only after
# bootstrap-fresh has verified the exact initial data inventory.
if [ "$WITH_YOMITOKU" -eq 1 ]; then
    printf '  追加OCRの専用環境とモデルを準備します。Yomitokuは非商用向けです。\n'
    "$MCS_PY" "$REPO/scripts/setup_yomitoku.py" --root "$MCS_ROOT" \
        || die "OCR専用環境の導入に失敗しました。既存モデルは保持しています"
    sum "追加OCR: $MCS_ROOT/ocr-venv/bin/yomitoku（利用開始は別途設定）"
fi
# -------------------------------------------------------- 3. plugin
say "$(_install_stage_label plugin)"
_install_progress plugin running
if [ "$SKIP_PLUGIN" -eq 1 ]; then
    if [ "$RUNTIME_MODE" = standalone ]; then
        skip "MCS 単独接続では使用しません。独立接続機能が操作カードを提供します"
        sum "3/6 プラグイン:   MCS 単独接続では不要"
    else
        skip "--no-plugin のため省略します。Slack／Discord の操作カードを有効にする前に、このオプションなしで再実行してください（LINE WORKS では不要。docs/guides/LINEWORKS.md を参照）"
        sum "3/6 プラグイン:   省略（--no-plugin）"
    fi
else
    mkdir -p "$HERMES_HOME/plugins"
    if [ -e "$PLUGIN_LINK" ] && [ ! -L "$PLUGIN_LINK" ]; then
        die "$PLUGIN_LINK はリンクではありません。内容を確認・退避してから install.sh を再実行してください"
    fi
    if [ -L "$PLUGIN_LINK" ] && [ "$(readlink "$PLUGIN_LINK")" = "$REPO/hermes_plugin" ]; then
        skip "プラグインのリンクは設定済み → $REPO/hermes_plugin"
    else
        ln -sfn "$REPO/hermes_plugin" "$PLUGIN_LINK"
        ok "リンクを作成: $PLUGIN_LINK -> $REPO/hermes_plugin"
    fi
    if hermes_cli config get plugins.enabled 2>/dev/null \
            | grep -q "mcs-discord-commands"; then
        skip "プラグインは有効化済みです"
    elif hermes_cli plugins enable mcs-discord-commands --no-allow-tool-override; then
        ok "プラグインを有効化しました"
    else
        die "プラグインの有効化に失敗しました。Hermes の設定を修復するか、プロファイルの config.yaml の plugins.enabled に mcs-discord-commands を追加して install.sh を再実行してください"
    fi
    sum "3/6 プラグイン:   リンク作成・有効化済み"
fi

# Install the independent helper before either llama or the regular services
# can start using it. This is a prefix import; old open FDs remain sources.
say "$(_install_stage_label log_helper)"
_install_progress log_helper running
mkdir -p "$MCS_DATA"
"$MCS_PY" -I "$REPO/mcs/ops/run_log_install.py" "$MCS_ROOT" "$REPO" "$RECOVERY_DIR" \
    || die "ログの統合準備を確認できません。旧ログを保持して常駐サービスの登録前に停止しました。直前に表示された案内（取込み済みの旧ログが変わった場合は retire-drifted のコマンド）に従ってから再実行してください"
RUN_LOG_HELPER="$("$MCS_PY" -I "$REPO/mcs/ops/run_log_install.py" --helper-path \
    "$MCS_ROOT" "$REPO" "$RECOVERY_DIR" --require-installed)" \
    || die "ログ処理の配置を確認できません。常駐サービスの登録前に停止しました"

# Wait until the AI server proves a non-empty model list through the same
# llm_serving probe used by preflight and rerun decisions. The wait only
# observes; a timeout is a failed start, never a false "started" report.
LLM_WAIT_SECONDS="${MCS_INSTALL_LLM_WAIT_SECONDS:-300}"
case "$LLM_WAIT_SECONDS" in *[!0-9]*|'') LLM_WAIT_SECONDS=300 ;; esac
# The server writes to the unified run log; its launchd plist discards stdout and stderr.
LLM_WAIT_HINT="${LLM_WAIT_SECONDS}秒待ちました。AI サーバーの出力は $MCS_DATA/mcs.log に残ります。原因を解消してから install.sh を再実行してください。大きいモデルの読み込みが間に合わないだけなら、MCS_INSTALL_LLM_WAIT_SECONDS=900 のように待つ秒数を指定して再実行できます"
wait_llm_serving() {
    _wl_seconds="$LLM_WAIT_SECONDS"
    # Count real elapsed time: the probe itself can take seconds per pass, so
    # incrementing only by the sleep would overrun the configured limit.
    _wl_start="$(date +%s)"
    while [ $(( $(date +%s) - _wl_start )) -le "$_wl_seconds" ]; do
        if llm_serving; then return 0; fi
        [ $(( $(date +%s) - _wl_start )) -lt "$_wl_seconds" ] || break
        sleep 2
    done
    return 1
}

# The ids the serving server reports in /v1/models, one per line; empty on any
# transport or shape failure. llama.cpp reports the plist's --alias verbatim as
# the id, so a quantization-qualified MODEL_NAME either is or is not the
# serving id — an older model or a foreign server on the port never matches.
llm_live_ids() {
    _lli_py="${MCS_PY:-}"
    if [ -z "$_lli_py" ]; then _lli_py="$(command -v python3 || true)"; fi
    [ -n "$_lli_py" ] || return 1
    curl -sf --noproxy "*" --max-filesize 1048576 -m 3 "$LLM_MODELS_URL" 2>/dev/null | "$_lli_py" -c '
# mcs-model-list-probe
import json, sys
try:
    value = json.load(sys.stdin)
    rows = value.get("data") if isinstance(value, dict) else None
    if not isinstance(rows, list):
        raise ValueError
    ids = [row["id"] for row in rows
           if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()]
except (ValueError, RecursionError):
    raise SystemExit(1) from None
for row_id in ids:
    print(row_id)
' 2>/dev/null
}

# Exact membership of the installer's model in the serving list. The saved
# local_llm.model is the semantic approval fingerprint, so recording the
# expected name while another model answers would bind approvals to a model
# that never produced them; a mismatch never heals itself while the same
# server process stays up.
LIVE_MODEL_IDS=""
confirm_live_model() {
    LIVE_MODEL_IDS="$(llm_live_ids)"
    [ -n "$LIVE_MODEL_IDS" ] || return 1
    printf '%s\n' "$LIVE_MODEL_IDS" | grep -qxF "$1"
}

# Space-joined live ids for operator-facing mismatch messages.
live_model_list() {
    if [ -n "$LIVE_MODEL_IDS" ]; then printf '%s' "$LIVE_MODEL_IDS" | tr '\n' ' '
    else printf '応答なし'; fi
}

# -------------------------------------------------- 4. local LLM server
say "$(_install_stage_label llm)"
_install_progress llm running
# The model the running ai.mcs.llamaserver is known to load; empty while none is.
LLAMA_MODEL_LIVE=""
if [ "$SKIP_LLM" -eq 1 ]; then
    skip "--no-llm のため省略します。別途 OpenAI 互換サーバーを 127.0.0.1:8080 で動かしてください"
    sum "4/6 ローカルAI:      省略（--no-llm）"
elif [ "$OS" != Darwin ]; then
    skip "AI の常駐設定は macOS 専用です。別途 OpenAI 互換サーバーを 127.0.0.1:8080 で動かしてください"
    sum "4/6 ローカルAI:      macOS 以外のため省略"
else
    SERVING=0
    if llm_serving; then SERVING=1; fi
    # hermes manages its own llama.cpp agent — never start a second one. Even
    # an unloaded plist returns at every login, so installing a MCS-managed
    # server (or moving the pinned models away) while the file exists would
    # set up a fight over the port on the next reboot — in either mode the
    # migration waits until the operator removes the registration.
    if [ -f "$HERMES_LLAMA_PLIST" ]; then
        if loaded ai.hermes.llamacpp; then
            skip "Hermes 管理の AI（ai.hermes.llamacpp）が起動済みです。ポート8080を使用します"
            sum "4/6 ローカルAI:      Hermes 管理の AI が起動済み（ai.hermes.llamacpp）"
        elif [ "$SERVING" -eq 1 ]; then
            skip "ai.hermes.llamacpp は未起動ですがポート8080に応答があるため、既存サーバーを保持します"
            sum "4/6 ローカルAI:      ポート8080の既存サーバーを保持"
        elif [ "$RUNTIME_MODE" = standalone ]; then
            warn "Hermes 管理の AI の登録（${HERMES_LLAMA_PLIST}）が残っていますが、起動しておらずポート8080の応答もありません。"
            warn "この登録はログインのたびに読み込まれるため、MCS 管理のサーバーの導入とモデルの移動は行いませんでした。"
            warn "Hermes 側のサーバーを使い続ける場合は、次のコマンドで起動してください:"
            warn "  launchctl bootstrap gui/$(id -u) $(shell_quote "$HERMES_LLAMA_PLIST")"
            warn "MCS 管理のサーバーへ移す場合は、登録を削除してから install.sh を再実行してください"
            warn "（固定版と一致するモデルは自動で移動し、再取得は不要です）:"
            warn "  rm $(shell_quote "$HERMES_LLAMA_PLIST")"
            sum "4/6 ローカルAI:      注意: Hermes 管理の登録が残っています。上の対処を確認してください"
        else
            warn "Hermes 管理の $HERMES_LLAMA_PLIST は未起動で、ポート8080の応答もありません。次のコマンドで起動してください:"
            warn "  launchctl bootstrap gui/$(id -u) $(shell_quote "$HERMES_LLAMA_PLIST")"
            sum "4/6 ローカルAI:      注意: ai.hermes.llamacpp は未起動です。上の対処を確認してください"
        fi
    elif [ "$SERVING" -eq 1 ] && [ ! -f "$LLAMA_PLIST" ] && ! loaded ai.mcs.llamaserver; then
        skip "ポート8080の OpenAI 互換サーバーは応答しているため保持します"
        sum "4/6 ローカルAI:      ポート8080の既存サーバーを保持"
    else
        prepare_llama_files
        # A loaded job keeps its old definition until bootout/bootstrap, so a
        # reload deferred by an earlier run stays pending until it happens.
        _reload_pending="$MCS_DATA/.llama-reload-pending"
        _valid_reload_pending() {
            [ -f "$_reload_pending" ] && [ ! -L "$_reload_pending" ] || return 1
            [ -n "$(find -P "$_reload_pending" -prune -type f -user "$(/usr/bin/id -u)" -links 1 ! \( -perm -020 -o -perm -002 \) -print 2>/dev/null)" ]
        }
        _clear_reload_pending() {
            if [ ! -e "$_reload_pending" ] && [ ! -L "$_reload_pending" ]; then return 0; fi
            _safe_dir "$MCS_DATA" && _valid_reload_pending && rm -f "$_reload_pending"
        }
        _mark_reload_pending() {
            _safe_dir "$MCS_DATA" || return 1
            if [ -e "$_reload_pending" ] || [ -L "$_reload_pending" ]; then
                # Never truncate or overwrite an existing entry; keep a verified marker as-is.
                _valid_reload_pending
                return $?
            fi
            _rp_tmp="$(mktemp "$MCS_DATA/.llama-reload-pending.XXXXXXXX" 2>/dev/null)" || return 1
            _rp_ok=0
            if [ -n "$(find -P "$_rp_tmp" -prune -type f -user "$(/usr/bin/id -u)" -links 1 -perm 0600 -print 2>/dev/null)" ] \
                    && _safe_dir "$MCS_DATA" \
                    && ln "$_rp_tmp" "$_reload_pending" 2>/dev/null; then
                _rp_ok=1
            fi
            rm -f "$_rp_tmp" 2>/dev/null || :
            if [ "$_rp_ok" -eq 1 ]; then
                _valid_reload_pending
                return $?
            fi
            _valid_reload_pending
        }
        _reload_was_pending=0
        if _valid_reload_pending; then _reload_was_pending=1; _changed=1; fi
        if ! loaded ai.mcs.llamaserver; then
            bootstrap_agent ai.mcs.llamaserver "$LLAMA_PLIST" \
                || die "AI サーバーの起動に失敗しました。$LLAMA_PLIST を確認し install.sh を再実行してください"
            _clear_reload_pending || :
            wait_llm_serving \
                || die "AI サーバーは登録されましたが /v1/models のモデル一覧を確認できません。$LLM_WAIT_HINT"
            confirm_live_model "$MODEL_NAME" \
                || die "AI サーバーは登録されましたが、応答したモデル（$(live_model_list)）が導入した $MODEL_NAME と一致しません。ポート8080に別の AI サーバーが残っている可能性があります。lsof -nP -iTCP:8080 -sTCP:LISTEN で確認し、原因を解消してから install.sh を再実行してください"
            LLAMA_MODEL_LIVE="$MODEL_NAME"
            ok "AI サーバーの常駐サービスを起動しました"
            sum "4/6 ローカルAI:      AI サーバーを起動"
        elif [ "$_changed" -eq 0 ]; then
            wait_llm_serving \
                || die "AI サーバーは起動済みですが /v1/models のモデル一覧を確認できません。$LLM_WAIT_HINT"
            if confirm_live_model "$MODEL_NAME"; then
                LLAMA_MODEL_LIVE="$MODEL_NAME"
                skip "AI サーバーは起動済みで、起動設定にも変更はありません"
                sum "4/6 ローカルAI:      AI サーバーは起動済み"
            else
                warn "AI サーバーは起動済みですが、応答したモデル（$(live_model_list)）が起動設定の $MODEL_NAME と一致しません。設定の AI モデル名（local_llm.model）は変えずに残します。別のサーバーがポート8080を使っていないか lsof -nP -iTCP:8080 -sTCP:LISTEN で確認し、AI サーバーを正しい設定で起動し直してから install.sh を再実行してください"
                sum "4/6 ローカルAI:      注意: 応答モデルが起動設定と異なります（上の注意を参照）"
            fi
        elif [ "$SERVING" -eq 1 ]; then
            # never interrupt a serving model mid-request — tell the user
            _reload_marked=1
            _mark_reload_pending || {
                _reload_marked=0
                warn "再起動待ちの記録を保存できません。次回の install.sh ではこの注意を表示しません"
            }
            if [ "$_reload_was_pending" -eq 1 ]; then
                warn "以前に更新した AI サーバーの起動設定がまだ反映されていません。稼働中の処理は保持しました。処理が終わってから次を実行して反映してください:"
            else
                warn "AI サーバーの起動設定を更新しましたが、稼働中の処理は保持しました。処理が終わってから次を実行して反映してください:"
            fi
            # bootout returns before the job is gone; bootstrapping it at once is
            # rejected (5: Input/output error), so wait for the unload first.
            warn "  launchctl bootout gui/$(id -u)/ai.mcs.llamaserver; n=0; while [ \$n -lt 60 ] && launchctl print gui/$(id -u)/ai.mcs.llamaserver >/dev/null 2>&1; do sleep 1; n=\$((n+1)); done; launchctl bootstrap gui/$(id -u) $(shell_quote "$LLAMA_PLIST") && rm -f $(shell_quote "$_reload_pending")"
            # The daily idle restart loads a pending plist only when the serving
            # model stays the same (llamacpp_restart_if_idle.sh); only this
            # installer records a new model as local_llm.model.
            if ! confirm_live_model "$MODEL_NAME"; then
                warn "  AI モデルが変わるため、毎日の定期再起動では反映しません。上のコマンドで反映した後、install.sh を再実行して設定の AI モデル名をそろえてください"
            elif [ "$_reload_marked" -eq 1 ] && [ "$SKIP_SERVICES" -eq 0 ]; then
                warn "  実行しなくても、AI サーバーの毎日の定期再起動が、処理の無いときにこの設定で読み込み直します"
            fi
            sum "4/6 ローカルAI:      起動設定を更新、再起動待ち（上の注意を参照）"
        else
            launchctl bootout "gui/$(id -u)/ai.mcs.llamaserver" 2>/dev/null || true
            bootstrap_agent ai.mcs.llamaserver "$LLAMA_PLIST" \
                || die "AI サーバーの起動に失敗しました。$LLAMA_PLIST を確認し install.sh を再実行してください"
            _clear_reload_pending || :
            wait_llm_serving \
                || die "AI サーバーは再起動しましたが /v1/models のモデル一覧を確認できません。$LLM_WAIT_HINT"
            confirm_live_model "$MODEL_NAME" \
                || die "AI サーバーは再起動しましたが、応答したモデル（$(live_model_list)）が導入した $MODEL_NAME と一致しません。ポート8080に別の AI サーバーが残っている可能性があります。lsof -nP -iTCP:8080 -sTCP:LISTEN で確認し、原因を解消してから install.sh を再実行してください"
            LLAMA_MODEL_LIVE="$MODEL_NAME"
            ok "更新した設定で AI サーバーを再起動しました"
            sum "4/6 ローカルAI:      設定変更に合わせて AI サーバーを再起動"
        fi
    fi
fi

# ------------------------------------------- 5. launchd + hermes cron
_verify_root_alias || die "設定フォルダーのリンクが変更されました。記録を保持してください"
verify_split_runtime
# A saved local_llm.model names the model that produced local results. Once the
# installer's server runs another model, the saved name follows it; an unset
# name or a server of the operator's own (local_llm.url) is left as it is.
# The name is part of the semantic candidate fingerprint, so a semantic block
# past legacy or carrying promotion evidence keeps it until the owner re-approves.
if [ -n "$LLAMA_MODEL_LIVE" ]; then
    _model_sync=0
    "$MCS_PY" - "$REPO" "$LLAMA_MODEL_LIVE" <<'PYMODEL' || _model_sync=$?
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "mcs"))
import _mcs_path
import config_edit

model = sys.argv[2]

def stale(cfg):
    local = cfg.get("local_llm")
    return (isinstance(local, dict) and local.get("url") is None
            and isinstance(local.get("model"), str) and local["model"] != model)

def approval_bound(cfg):
    sem = cfg.get("semantic")
    if sem is None:
        return False
    return (not isinstance(sem, dict) or sem.get("fact_source", "legacy") != "legacy"
            or any(key in sem for key in ("fact_source_gate", "fact_source_evidence",
                                           "fact_source_approval")))

try:
    # The plain file decides the usual no-op; the verified view decides the edit.
    plain = config_edit._parse(config_edit._snapshot()[0])
    if not stale(plain):
        raise SystemExit(0)
    if approval_bound(plain):
        raise SystemExit(3)
    cfg = config_edit.read_strict()
    if not stale(cfg):
        raise SystemExit(0)
    if approval_bound(cfg):
        raise SystemExit(3)
    _, errors = config_edit.apply({"local_llm.model": model}, expected=cfg, origin="install_runtime")
except (OSError, ValueError, TypeError, RecursionError):
    raise SystemExit(1) from None
raise SystemExit(1 if errors else 2)
PYMODEL
    case "$_model_sync" in
        0) ;;
        2) ok "設定の AI モデル名（local_llm.model）を、起動中の $LLAMA_MODEL_LIVE に合わせました" ;;
        3) warn "設定の AI モデル名（local_llm.model）は、起動中の $LLAMA_MODEL_LIVE と異なりますが変えていません。意味解析の候補の評価・承認（semantic.fact_source）がこのモデル名に結び付いており、変えると承認が外れて意味解析が止まります。モデル名を変えるときは、新しいモデルで評価をやり直して承認を受けてください" ;;
        *) warn "設定の AI モデル名（local_llm.model）を、起動中の $LLAMA_MODEL_LIVE に合わせられませんでした。設定を確認し、mcs_setup.py init の「AIモデル名」に $LLAMA_MODEL_LIVE を指定してください" ;;
    esac
fi
say "$(_install_stage_label services)"
_install_progress services running
# the agents stage 5/6 load log to / watch these — they must exist first
# (new ones are 0700 via umask; existing modes are kept)
mkdir -p "$MCS_ROOT" "$MCS_DATA" "$MCS_DATA/cmd" "$MCS_DATA/cmd_int"
# Installs before umask 077 left the watchdog's tool, repo_path and plist
# readable by others, and services refuse the watchdog as unowned unless they
# are private. Stage 5 runs before stage 6 republishes them, so tighten them
# here. Links and files others can write are left alone (the tool's bytes are
# not verified). A failed repair only warns: the ownership check refuses itself.
_private_recovery_file() {  # <mode> <file>
    if [ ! -e "$2" ] && [ ! -L "$2" ]; then return 0; fi
    _prf_dir="$(dirname "$2")"
    _prf_uid="$(/usr/bin/id -u)"
    if [ ! -L "$_prf_dir" ] && [ -f "$2" ] && [ ! -L "$2" ] \
            && [ -n "$(find -P "$2" -prune -type f -user "$_prf_uid" -links 1 -perm "0$1" -print 2>/dev/null)" ]; then
        return 0
    fi
    if [ -L "$_prf_dir" ] || [ ! -f "$2" ] || [ ! -e "$2" ] || [ -L "$2" ] \
            || [ -z "$(find -P "$2" -prune -type f -user "$_prf_uid" -links 1 ! \( -perm -020 -o -perm -002 \) -print 2>/dev/null)" ] \
            || ! chmod "$1" "$2"; then
        warn "$2 のアクセス権を $1 に変更できませんでした。所有者と、他のユーザーが書き込めないことを確認してください。変更できるまで、復旧監視の Python の切替えは止まります"
    fi
}
_private_recovery_file 700 "$RECOVERY_DIR/mcs_recover.py"
_private_recovery_file 600 "$RECOVERY_DIR/repo_path"
_private_recovery_file 600 "$WATCH_PLIST"
if [ "$SKIP_SERVICES" -eq 1 ]; then
    skip "--no-services のため登録を省略します。初期設定後の手順は最後に表示します"
    sum "5/6 常駐サービス: 省略（--no-services）"
elif "$MCS_PY" "$SETUP" services; then
    ok "常駐サービスを登録しました"
    sum "5/6 常駐サービス: 登録済み（Python: ${MCS_PY}）"
else
    die "常駐サービスの登録に問題があります。deployment/launchagents/README.md を確認し install.sh を再実行してください"
fi

# --------------------------------- 6. update recovery (independent)
say "$(_install_stage_label recovery)"
_install_progress recovery running
if [ "$SKIP_RECOVERY" -eq 1 ]; then
    skip "--no-recovery のため省略します"
    sum "6/6 復旧: 省略（--no-recovery）"
else
    if [ "$OS" = Darwin ]; then
        RECOVERY_PYTHON="$(recovery_runtime_ok "$MCS_PY")" \
            || die "復旧用 Python の安全性が確認できません。段階6は導入していません。別の Python へ自動切替はしていません"
    fi
    mkdir -p "$RECOVERY_DIR"
    RECOVERY_SRC="$REPO/deployment/recovery/mcs_recover.py"
    RECOVERY_DST="$RECOVERY_DIR/mcs_recover.py"
    # One helper publishes the same captured entry bytes after their complete bundle.
    _rchanged="$("$MCS_PY" "$REPO/deployment/recovery/prepare_recovery.py" "$RECOVERY_SRC" "$RECOVERY_DIR")" \
        || die "復旧ツールの世代を確認できません。既存の復旧ツールを保持して中止しました"
    case "$_rchanged" in 0|1) ;; *) die "復旧ツールの配置結果を確認できません" ;; esac
    # the tool runs outside the repo — record which checkout it recovers
    printf '%s\n' "$REPO" > "$RECOVERY_DIR/repo_path.tmp"
    if publish "$RECOVERY_DIR/repo_path.tmp" "$RECOVERY_DIR/repo_path"; then _rchanged=1; fi
    ok "復旧ツール: $RECOVERY_DST"

    if [ "$OS" = Darwin ]; then
        mkdir -p "$AGENTS_DIR"
        sed -e "s|__RECOVERY__|$(xml_sed "$RECOVERY_DIR")|g" \
            -e "s|__RUN_LOG_HELPER__|$(xml_sed "$RUN_LOG_HELPER")|g" \
            -e "s|__DATA__|$(xml_sed "$MCS_DATA")|g" \
            -e "s|__RECOVERY_PYTHON__|$(xml_sed "$RECOVERY_PYTHON")|g" \
            "$RECOVERY_TEMPLATE" \
            > "$WATCH_PLIST.tmp"
        if publish "$WATCH_PLIST.tmp" "$WATCH_PLIST"; then _rchanged=1; fi
        if [ "$_rchanged" -eq 0 ] && loaded org.mcs.recovery; then
            skip "復旧監視は起動済みで変更はありません"
            sum "6/6 復旧: 復旧監視は起動済み"
        else
            launchctl bootout "gui/$(id -u)/org.mcs.recovery" 2>/dev/null || true
            bootstrap_agent org.mcs.recovery "$WATCH_PLIST" \
                || die "復旧監視を起動できません。$WATCH_PLIST を確認してください（起動: launchctl bootstrap gui/$(id -u) $(shell_quote "$WATCH_PLIST")）。その後 install.sh を再実行してください"
            ok "復旧監視を起動しました（15分ごと）"
            sum "6/6 復旧: 復旧監視を起動・再起動"
        fi
    else
        skip "復旧監視の自動登録は macOS 専用です。定期実行を別途設定してください"
        sum "6/6 復旧: ツールを導入。macOS 以外のため復旧監視登録を省略"
    fi
fi

# ------------------------------------------------------------ opt-outs
# The updater's plan reports these so a reinstall repeats the same opt-outs
# without asking (mcs_update.INSTALL_ARGS; --no-services is the updater's own).
# Updater runs add migration/repair opt-outs the operator did not choose.
say "$(_install_stage_label options)"
_install_progress options running
if [ -z "${MCS_UPDATE_REINSTALL:-}" ]; then
    "$MCS_PY" "$REPO/mcs/ops/install_options.py" save "$MCS_ROOT/config.json" "$MCS_DATA/install_options.json" "$OPTIONS_BASE" "$@" \
        || die "ソフトの準備は途中まで反映されています。導入設定を確認してから再実行してください"
elif [ "${OPTIONS_BASE#migrate:}" != "$OPTIONS_BASE" ]; then
    "$MCS_PY" "$REPO/mcs/ops/install_options.py" migrate "$MCS_ROOT/config.json" "$MCS_DATA/install_options.json" "${OPTIONS_BASE#migrate:}" \
        || die "ソフトの準備は途中まで反映されています。導入設定を確認してから再実行してください"
else
    _options_current="${OPTIONS_BASE#skip:}"
    "$MCS_PY" "$REPO/mcs/ops/install_options.py" verify "$MCS_ROOT/config.json" "$MCS_DATA/install_options.json" "$_options_current" \
        || die "ソフトの準備は途中まで反映されています。導入設定を確認してから再実行してください"
fi
_install_progress "done" complete

# ------------------------------------------------------------ summary
# Software preparation succeeded; a later setup failure has its own guidance.
trap '_install_stage_cleanup' EXIT
SETUP_STATUS=0
_init_completed=0
PYQ="$(shell_quote "$MCS_PY")"
MCSQ="$(shell_quote "$MCS_SHIM")"
# `-m` resolves only from the checkout: install.sh may run from elsewhere.
INREPO="cd $(shell_quote "$REPO") &&"
# Display-only hint from the verified top-level config read in install.sh;
# `mcs_setup.py check` still performs the full configuration validation.
_configured="$CONFIG_CONFIGURED"
# The standalone connection setup the machine still owes, read back from the
# live configuration rather than the per-run switch flag: a switch interrupted
# after its commit — or a setup the operator deferred — owes exactly the same
# pieces on every later run, and the connectors fail closed while they are
# missing. The bot credentials live outside the configuration, so every
# transport a destination uses (cards, patient, system or まとめ配信) is also
# checked for loadable credentials — presence only, no value is printed.
# Probe failure only loses the reminder, so it reads as no debt.
_standalone_scope_debt() {
    [ "$RUNTIME_MODE" = standalone ] || return 1
    "$MCS_PY" -I - "$REPO/mcs" "$MCS_ROOT/config.json" "$MCS_ROOT" >/dev/null 2>&1 <<'PYDEBT'
import sys
sys.path.insert(0, sys.argv[1])
import _mcs_path
from mcs_util import load_config_checked
from mcs_config import transport_enabled, validate_standalone, validate_standalone_scope
from settings_cli import _standalone_credentials
cfg = load_config_checked(sys.argv[2], wait=False)
if not isinstance(cfg, dict):
    raise SystemExit(1)
owed = bool(validate_standalone(cfg) or validate_standalone_scope(cfg)) or any(
    transport_enabled(cfg, transport) and not _standalone_credentials(sys.argv[3], transport)
    for transport in ("slack", "discord"))
raise SystemExit(0 if owed else 1)
PYDEBT
}
# A switch to standalone keeps the carried-over settings but still owes the
# standalone-only connection setup: credentials and connectors live outside
# the shared configuration, where the probe cannot see them, so the switch
# run itself always offers the wizard — the probe only adds later runs.
_setup_pending=0
_scope_debt=0
_switch_owes_setup=0
if _standalone_scope_debt; then _scope_debt=1; fi
if [ "$_runtime_switched" -eq 1 ] && [ "$RUNTIME_MODE" = standalone ]; then _switch_owes_setup=1; fi
if [ "$_configured" -eq 0 ]; then _setup_pending=1; fi
if [ "$_scope_debt" -eq 1 ] || [ "$_switch_owes_setup" -eq 1 ]; then _setup_pending=1; fi
# The migration checklist keeps what this run started with: an init that
# settles the debt below must not hide the Hermes-side steps it now needs.
_migration_debt="$_scope_debt"
printf '\n============================================================\n'
if [ "$_runtime_switched" -eq 1 ]; then
    printf 'ソフトの準備が完了しました。実行方法を %s に切り替えました。\n' "$RUNTIME_MODE"
    if [ "$_setup_pending" -eq 1 ]; then
        printf '単独接続で通知を使うには、接続情報の登録が必要です。保存済みの設定は引き継がれます。\n'
    fi
elif [ "$_configured" -eq 1 ] && [ "$_scope_debt" -eq 1 ]; then
    printf 'ソフトの準備が完了しました。保存済みの設定を引き継ぎました。\n'
    printf '単独接続で通知を使うには、接続情報の登録が必要です。\n'
elif [ "$_configured" -eq 1 ]; then
    printf 'ソフトの準備が完了しました。保存済みの基本設定を引き継ぎました。\n'
else
    printf 'ソフトの準備が完了しました。まだ利用開始前の初期設定が必要です。\n'
fi
printf '%s' "$SUMMARY"
printf '============================================================\n'
if [ "$_setup_pending" -eq 1 ]; then
if { [ "$_runtime_switched" -eq 1 ] || [ "$_scope_debt" -eq 1 ]; } && [ "$_configured" -eq 1 ]; then
printf '\n切替後の設定では、保存済みの項目は引き継がれます。不足している接続情報だけを確認します。\n'
else
printf '\n初期設定で用意するもの\n'
printf '  事業所の共有MCSアカウントのログインIDとパスワードを用意します。\n'
printf '  パスワードは初期設定の非表示の入力欄と、専用ChromeのMCSログイン画面で、本人が入力します。\n'
printf '  投稿を取り込むには、専用 Chrome の起動・MCS へのログインが必要です。\n'
if [ "$WITH_TAILSCALE" -eq 1 ]; then
    printf '  職場のTailscaleアカウントと、最初の管理者本人が使うMacかiPhoneを用意します。\n'
    printf '  管理者はまちそいを使う職員や共用PCを登録する人です。\n'
fi
if [ "$DEFER_SETUP" -eq 0 ]; then
    printf '  初めての方には「必要な項目だけ設定する」をおすすめします。\n'
    printf '  設定する機能を絞る場合は「必要な機能を選ぶ（複数選択可）」に進みます。\n'
fi
printf '  外部チャットへの通知は任意です。後から追加できます（新しく使う場合の推奨はSlackです）。\n'
fi
if [ "$DEFER_SETUP" -eq 1 ]; then
    printf '\n質問票の回答はまだ設定に反映されていません。初期設定は後で行います。\n'
elif [ "$SKIP_SERVICES" -eq 1 ]; then
    printf '\n--no-services のため、サービスを起動する初期設定は後で行います。\n'
elif [ -t 0 ] && [ -t 1 ]; then
    printf '\n  1) 続けて初期設定を始める（推奨）\n  2) 後で設定する（ログイン情報が手元にない場合）\n'
    if ! choose '選択 [1・推奨 / 2 / 0・終了]: '; then
        _answer=2
        printf 'ソフトの準備は完了しています。初期設定は後で再開できます。\n'
    fi
    if [ "$_answer" = 1 ]; then
        "$MCS_PY" "$SETUP" init || SETUP_STATUS=$?
        if [ "$SETUP_STATUS" -eq 0 ]; then
            _init_completed=1
        else
            printf '\nソフトの準備は完了していますが、初期設定は完了していません。\n'
            printf '上に表示された未完了の項目から再開してください。\n'
        fi
    fi
fi
fi
# Explicit installer lifecycle only; ordinary runtime startup never creates an intent.
# The channel preparation needs the connection credentials, so it waits out the
# scope debt; a completed init settles that debt and is re-probed here.
if [ "$_init_completed" -eq 1 ]; then
    _scope_debt=0
    if _standalone_scope_debt; then _scope_debt=1; fi
fi
_slack_channels_fit=0
if [ "$SETUP_STATUS" -eq 0 ] && [ "$_configured" -eq 1 ] && [ "$_scope_debt" -eq 0 ] \
        && { [ "$_switch_owes_setup" -eq 0 ] || [ "$_init_completed" -eq 1 ]; }; then
    _slack_channels_fit=1
fi
if [ "$_slack_channels_fit" -eq 1 ]; then
    if [ "$SKIP_SERVICES" -eq 1 ]; then
        skip "Slack専用チャンネルの自動準備は --no-services のため省略します。後で mcs setup で再開できます"
    else
        "$MCS_PY" "$SETUP" slack-channels || SETUP_STATUS=$?
    fi
fi
# Show follow-up steps for this install.
printf '\n次にすること（上から順に）:\n'
# The migration checklist belongs to machines that operated in Hermes mode
# before: a fresh standalone installation (never configured) has no Hermes-side
# bot connections to stop, however much connection setup it still owes.
if [ "$RUNTIME_MODE" = standalone ] && [ "$_configured" -eq 1 ] && [ "$_runtime_switched" -eq 1 ]; then
    printf '\n    切替に関する確認:\n'
    printf '    - 同じBot認証情報で二重に接続しないよう、Hermes側のSlack/Discord接続を停止・無効化してください。\n'
    printf '      Hermes連携のinboxを独立モードのhostは処理しません。\n'
elif [ "$RUNTIME_MODE" = standalone ] && [ "$_configured" -eq 1 ] && [ "$_migration_debt" -eq 1 ]; then
    # The debt alone cannot tell a former Hermes machine from a standalone
    # installation whose connection setup is merely unfinished.
    printf '\n    切替に関する確認:\n'
    printf '    - Hermes連携から切り替えた場合は、同じBot認証情報で二重に接続しないよう、Hermes側のSlack/Discord接続を停止・無効化してください。\n'
    printf '      Hermes連携のinboxを独立モードのhostは処理しません。\n'
elif [ "$_runtime_switched" -eq 1 ] && [ "$RUNTIME_MODE" = hermes ]; then
    printf '\n    切替に関する確認:\n'
    printf '    - Hermesのgatewayとプラグイン接続が有効であることを確認してください。\n'
    if [ "$SKIP_SERVICES" -eq 1 ]; then
        printf '    - --no-services のため、独立モードのhostは停止していません。同じBot認証情報で二重に接続しないよう、Hermes側の接続を有効にする前に services で停止してください。\n'
    else
        printf '    - 独立モードのhostは停止済みです。同じBot認証情報の接続がHermes側で有効になるまで通知は届きません。\n'
    fi
fi
# The leftover hermes llama registration is a machine-state debt of its own,
# independent of any connection setup or migration history: it loads at every
# login and fights the MCS-managed server for the port, so it is called out
# whenever a standalone machine still carries the file.
if [ "$RUNTIME_MODE" = standalone ] && [ "$SKIP_LLM" -eq 0 ] && [ "$OS" = Darwin ] && [ -f "$HERMES_LLAMA_PLIST" ]; then
    # Deferred setup and service exclusions are not all saved for a second run.
    # Refer to the original command without echoing arguments supplied by the operator.
    _install_again='install.sh を再実行してください。'
    if [ "$DEFER_SETUP" -eq 1 ]; then
        _install_again='今回の導入コマンドを同じ引数で再実行してください。--defer-setup や指定した除外オプションも残してください。'
    fi
    if loaded ai.hermes.llamacpp 2>/dev/null; then
        printf '    - ポート8080のAIは現在もHermes管理のサーバー（ai.hermes.llamacpp）が応答しています。このまま利用できます。\n'
        printf '      完全に独立させる場合は、Hermes側のサーバーを止めて登録を外し、%s\n' "$_install_again"
        printf '      保存済みのモデルは固定版と一致すれば自動で移動し、再取得は不要です。\n'
        printf '        launchctl bootout gui/%s/ai.hermes.llamacpp\n' "$(id -u)"
    else
        printf '    - Hermes管理のAIサーバーの登録が残っています。ログインのたびに読み込まれ、MCS管理のサーバーと競合します。\n'
        printf '      Hermes側を使い続ける場合はそのまま起動してください。使わない場合は登録を削除し、%s\n' "$_install_again"
        printf '      保存済みのモデルは固定版と一致すれば自動で移動し、再取得は不要です。\n'
    fi
    printf '        rm %s\n' "$(shell_quote "$HERMES_LLAMA_PLIST")"
    if [ "$DEFER_SETUP" -eq 0 ]; then
        printf '        sh %s install\n' "$(shell_quote "$REPO/scripts/mcs")"
    fi
fi
# A successful init can still defer Chrome sign-in. Read the saved choices once
# and return only fixed labels, never a login, destination or other config value.
_guidance=$("$MCS_PY" -I - "$REPO/mcs" "$MCS_ROOT/config.json" 2>/dev/null <<'PYGUIDANCE'
import sys
sys.path.insert(0, sys.argv[1])
import _mcs_path
import account_setup
import mcs_account
from mcs_util import load_config_checked
from setup_wizard import lineworks_setup_mode
cfg = load_config_checked(sys.argv[2], wait=False)
if cfg is None:
    raise SystemExit(1)
_, account = mcs_account.resolve_account(cfg)
path = "direct" if account_setup.direct_setup(cfg) else account_setup.branch(cfg)
print(lineworks_setup_mode(cfg), account, path)
PYGUIDANCE
) || _guidance="unknown unknown unknown"
read -r _lineworks_mode _account_state _account_path <<EOF
$_guidance
EOF
if [ "$_setup_pending" -eq 1 ] && [ "$_init_completed" -eq 0 ]; then
    if [ "$DEFER_SETUP" -eq 1 ]; then
        printf '    MCSにログインする前に、質問票の最後に表示された「mcs setup init --sections …」を実行し、内容を確認して保存してください。\n'
        printf '    参加メンバーの事業所と職種を取得しない場合は、オフで保存できたことを確認してください。未指定ならオンです。\n'
        printf '    手順を控えていない場合は、もう一度質問票を開いてください。\n       %s setup survey install\n' "$MCSQ"
    else
        printf '    基本設定や接続先の設定をまだ保存していない場合は、先に初期設定を開きます。\n       %s setup\n' "$MCSQ"
    fi
fi
case "$_account_state" in
    unbound)
        printf '    事業所の共有MCSアカウントをまだ登録していない場合は、専用Chromeでログインします。\n       %s setup browser\n' "$MCSQ" ;;
    bound|bound_duplicate|legacy_alias)
        printf '    事業所の共有MCSアカウントは登録済みです。\n' ;;
    alias_conflict)
        printf '    共有MCSアカウントの登録情報が一致しません。先に設定を点検してください。\n       %s setup check\n' "$MCSQ" ;;
    *)
        printf '    アカウントと通知の設定を読み取れませんでした。先に設定を点検してください。\n       %s setup check\n' "$MCSQ" ;;
esac
if [ "$SKIP_SERVICES" -eq 1 ]; then
    printf '    自動実行の登録を省略したため、定期収集を使う場合は初期設定後に登録します。\n       %s setup services\n' "$MCSQ"
fi
if [ "$_account_path" = direct ] || [ "$_account_path" = local-staff ]; then
    if [ "$_account_path" = direct ]; then
        printf '    固定URLや職員登録が未完了なら、テナント管理者本人がTailscaleにサインインし、端末とパスキーを登録します。\n'
    else
        printf '    既存の固定URLを使う場合は、必要に応じて職員と端末の登録を確認します。\n'
    fi
    printf '       %s setup accounts\n' "$MCSQ"
    printf '    有効にした固定URLを表示し、ブックマークします。\n       %s setup remote --url\n' "$MCSQ"
fi
if [ "$_lineworks_mode" = cards ] || [ "$_lineworks_mode" = text ]; then
    printf '\n    LINE WORKS の接続設定も必要です（詳しい説明: docs/guides/LINEWORKS.md）\n'
    printf '    初めて接続する場合は init で認証情報を登録します。登録済みなら check から進めてください。\n'
    for sub in init check; do
        printf '       %s %s -m lineworks_adapter %s\n' "$INREPO" "$PYQ" "$sub"
    done
    if [ "$_lineworks_mode" = text ]; then
        printf '    文字だけの通知では、LINE WORKS専用の常駐サービスは不要です。\n'
    elif [ "$RUNTIME_MODE" = standalone ]; then
        printf '    MCS が LINE WORKS の接続を起動します。専用サービスを別に起動しないでください。\n'
    else
        printf '    check が通ったら、次のコマンドで常駐サービスの設定ファイルを作ります。\n'
        printf '       %s %s -m lineworks_adapter service\n' "$INREPO" "$PYQ"
        printf '    登録と起動は docs/guides/LINEWORKS.md の手順5に沿って行ってください。\n'
    fi
fi
if [ "$SKIP_SERVICES" -eq 1 ]; then
    printf '\n    定期収集を使う場合に限り、サービスの登録と起動を確認してから初回の収集を点検します。\n'
else
    printf '\n    上の手順が済んだら、初期設定と初回の収集などを確認します（最長10分）。\n'
fi
printf '       %s setup postinstall\n' "$MCSQ"
if [ "$_account_path" = mcs-only ]; then
    printf '    初回の収集後、このMacで閲覧専用のまちそいを開けます。手順は docs/guides/LOCAL_CHAT.md の「起動」をご覧ください。\n'
fi
printf '    外部チャットへの通知を選んだ場合だけ、指定した通知先で受信を確認してください。\n'
if [ "$RUNTIME_MODE" = standalone ]; then
    printf '\n動作状況の確認: %s %s -m mcs_standalone status\n' "$INREPO" "$PYQ"
    printf '詳しい説明: docs/guides/STANDALONE.md\n'
fi
printf '\n困ったとき: %s doctor で残っている項目と対処を確認できます（手順書: docs/guides/EASY_SETUP.md）\n' "$MCSQ"
exit "$SETUP_STATUS"
