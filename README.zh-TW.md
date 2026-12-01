# Agent Traffic Control

![多個 agent，一條跑道，放行才能降落。](docs/assets/atc-banner.png)

[![Release](https://img.shields.io/github/v/release/yulinnliu/agent-traffic-control)](https://github.com/yulinnliu/agent-traffic-control/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](adapters/python/pyproject.toml)
![Works with Claude Code / Codex](https://img.shields.io/badge/works%20with-Claude%20Code%20%2F%20Codex-555.svg)

[English](README.md)

Agent Traffic Control（`atc`）是一套治理層，給一個人（Owner）同時讓好幾個
coding agent（Claude Code、Codex）在同一批 repository 上工作時使用：每條
branch 與 git worktree 只有一個 writer，交接寫明確切的 SHA，`main` 只會移到
審過、驗過的 commit。它不負責執行或分派 agent：它不是 gateway，也不是
orchestrator。

下面三項保證由工具把關，不靠 agent 讀了規則自己遵守：

- **`main` 只會移到審過、驗過的 SHA。** `atc integrate` 只在 Owner 自己執行時，
  把 `main` fast-forward 到一個 candidate，這個 candidate 由指定為已審查的那個
  確切 SHA 建出來，而且 integration verifier 要先在這個 candidate 上通過（只改
  任務紀錄的範圍改跑紀錄檢查；
  [`docs/WORKFLOW.md`](docs/WORKFLOW.md#5-the-owner-integrates)）。
- **每個 worktree 都寫明是誰的。** `atc task create` 用 harness 和 task ID
  鎖住每個 worktree；有未提交變更、或有還沒合進 `main` 的 commit 的
  worktree，`atc task close` 會拒絕；後者可以加 `--abandon` 結案，branch 的
  tip 會留成 tag `archive/<ID>`（[`docs/TASKS.md`](docs/TASKS.md)）。
- **hard deny 是 harness 的設定，不是文字。** 同一份 `hard-deny.yaml` 會變成
  Claude Code 的 `permissions.deny`、Codex 的 rules 區塊、git pre-commit hook，
  以及 Owner 在每台機器裝一次的 PreToolUse hook，被禁止的動作由 harness 直接
  拒絕（[`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md)）。

## 為什麼需要它

當 Claude Code、Codex 和你自己寫的工具都在動同一批 repository，下面這些問題
不是換一個 harness 就能解決的。這裡的規則各有對策：

- **兩個 session 寫同一條 branch。** 各自看自己的 diff 都沒錯，合在一起就壞了。
  一條 topic branch 同時只有一個 writer，轉交要明確交接。
- **session 從舊的 SHA 接著做。** 交接筆記寫的是當時的狀態，branch 早就往前走了。
  交接寫明 base SHA 和 target SHA，接手的一方在第一次修改前先重新核對 ref。
- **摘要寫「完成」，git 裡卻沒 push。** 下一個 session 信了摘要。runtime 證據和
  git 的可信度高於設計紀錄、交接筆記和工具自己的記憶。
- **A 工具開的 worktree，被 B 工具清掉。** 沒有任何地方記著它是誰的。
  worktree 的 git lock 寫著它的 harness 和任務。
- **agent 因為能 push 就 push 了。** 手上有憑證，被當成有權限。實際權限必須同時
  是任務授予、governance 允許、專案 policy 准許的。

## 安裝

需要 git。要裝完整 workspace 的話，另外需要 [uv](https://docs.astral.sh/uv/)。

### 只裝 skill，不用 Python

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
atc/scripts/link-skills.sh path/to/your-repo     # 所有 baseline skill
atc/scripts/link-skills.sh path/to/your-repo atc-worktree hami-writing-for-agents
```

`link-skills.sh` 讓 repository 自給自足：

- 把每個 skill 完整複製一份到 `.claude/skills/`、`.agents/skills/`、
  `.dsh/skills/`，成為受管副本。
- 把 governance 規則 vendor 進 `.atc/governance/`，bootloader 寫在
  `.atc/README.md`，來源和 revision 記在 `.atc/atc.lock`。
- repository 還沒有 `CLAUDE.md` 的話幫它加上，並在 `AGENTS.md` 的第一個章節
  之前插入指標行。

它寫出來的每個檔案都要 commit，所以只要 `AGENTS.md` 沒有
`## Integration verification` 章節，或是 Git 會忽略其中某個檔案，它就會在寫入
任何東西之前停下來。裝好之後，repository 不需要環境變數，也沒有指回這份
checkout 的路徑。屬於 repository 自己的檔案，它只會回報，不會去動。加
`--link` 改用 symlink；加 `--prune` 會移除正本已經不存在的 adapter。Windows
上請用 Git Bash 執行。

`atc-worktree`、`atc-review`、`atc-coordinator`、`atc-shared-skill` 這幾個
skill 會呼叫 `atc` 指令，所以每台機器要先安裝一次 release：

```sh
uv tool install --force "git+https://github.com/yulinnliu/agent-traffic-control@vX.Y.Z#subdirectory=adapters/python"
```

uv 會把 distribution `agent-traffic-control` 裝進它自己的 tool 環境，指令名稱是
`atc`（見 `docs/WORKFLOW.md` § Installing a release）。機器上如果已經用舊名稱
`atc-python-adapter` 裝過 `atc`，要先跑 `uv tool uninstall atc-python-adapter`
（見 `adapters/python/README.md`）。

### 完整 workspace

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
uv tool install --force "git+file:///<atc 的絕對路徑>@vX.Y.Z#subdirectory=adapters/python"
cd atc
atc init                                    # 建立 workspace.yaml 和 projects/ worktrees/ state/
atc add my-project --url <url>              # clone、登記、建立 ATC 檔案、驗證
atc doctor                                  # 主機與 workspace 檢查
```

`add` 可以再加 `--skills atc-worktree,hami-writing-for-agents`，在 baseline
之外多裝幾個選用的 adapter；如果你已經把 checkout 放在 `projects/<name>`，
省略 `--url` 就會直接用它。目錄要怎麼擺，寫在 `docs/LAYOUT.md`。`atc` 會從
目前目錄往上找最近的 `workspace.yaml`，找不到就用當初安裝它的那份 checkout；
`ATC_ROOT` 可以拿來覆蓋，但不是必要的。

### 讓已安裝的檔案保持最新

專案裡的 skill 檔和 `.atc/governance/` 都是 render 出來的副本。這個
repository 更新之後，要做的是重新 render，而不是手動去改：

```sh
atc/scripts/check-skills.sh path/to/your-repo        # current / drifted / orphaned / stale
atc/scripts/link-skills.sh --prune path/to/your-repo # 修復
atc sync                                             # 所有已登記的專案，各自在 main 上 commit
atc sync my-project --check                          # 只看一個專案，不寫入
atc sync --revision <sha>                            # 改用 Owner 指定的 main 上 SHA
```

render 出來的檔案都帶有 `managed-by: agent-traffic-control` 標記；沒有這個
標記的檔案就是專案自己的，工具永遠不會碰。`atc sync` 依已安裝的 release
render，也會刪掉正本已經不存在的受管副本。`workspace.yaml` 的
`skill_harnesses` 決定每個專案要在 `.claude/`、`.agents/`、`.dsh/` 哪幾個
目錄放副本（見 `docs/LAYOUT.md`）。

## 一個任務從開始到結束

一個任務分在幾個 session 裡進行：coordinator 開任務和結案，writer 改程式和
跑測試，reviewer 審確切的 SHA，Owner 整合和 push。`<ID>` 是任務 ID，`<sha>`
是審過的 commit：

```sh
atc task create "Fix the date parser" --project my-project  # coordinator：任務紀錄、branch、worktree
atc test <ID>                                               # writer：這次變更影響到的測試
atc integrate <ID> --sha <sha> --check                      # writer：mainline 檢查
atc test <ID> --candidate --sha <sha>                       # reviewer：在 candidate 上跑 verifier
atc integrate <ID> --sha <sha>                              # Owner：fast-forward main
atc task close <ID>                                         # coordinator：worktree、branch、scratch
atc push my-project                                         # Owner：發布 main
```

session 之間的流程由 `atc-coordinator` 和 `atc-review` 兩個 skill 負責；每一步
可能遇到的拒絕寫在 [`docs/WORKFLOW.md`](docs/WORKFLOW.md)。

## Skills

沒有特別標註的 skill 都由模型自己判斷何時使用；標註 user-invoked 的要由使用者
叫用。叫 `atc-<name>` 的 skill 教你用某個 `atc` 指令；叫 `hami-<name>` 的 skill
講 agent 的工作習慣，不呼叫 `atc` 指令，在任何 repository 都能用。

- **atc-worktree**：建立、接續、檢查、清理每個 topic 的 worktree，它屬於誰記在
  git 裡。
- **atc-coordinator**：協調一個任務的 writer session 和 reviewer session：開
  任務、替兩邊寫 brief、針對確切的 SHA 交給 Owner 整合與 push 的命令、從 Git
  讀取完成狀態，最後結案。
- **atc-review**：兩個互相看不到的 session 之間的 writer／reviewer 流程，不管
  訊息怎麼傳：步驟回報、review、verdict 區塊和整合檢查。
- **atc-shared-skill**：建立共用 skill，以及它 render 給各工具的副本。
- **hami-handoff-reminder**：判斷現在該交接、壓縮 context，還是寫交接筆記。
- **hami-retro**（user-invoked）：回顧一段 session 紀錄，提出可以改進的地方。
- **hami-writing-for-agents**：寫 skill、`AGENTS.md` 和指標時的參考。
- **hami-token-audit**：找出 repository 裡每次都要付的 context 成本。
- **hami-token-hygiene**：把會產生大量輸出的工作委派出去時，讓 session 的
  token 用量壓低。
- **hami-offload-to-chatgpt**：把研究題目整理成一份可以獨立使用的 prompt，
  交給網頁版模型。

## 指令

`atc --help` 列出所有指令，每個指令的參數用 `atc <command> --help` 查。
[`adapters/python/README.md` § Commands](adapters/python/README.md#commands)
列出每個指令的用途和參考文件；exit code、`--json`、輸出與命名見
`shared/conformance/CLI.md`。

## atc-testkit

atc-testkit 負責驗證規則裡和 pytest 有關的部分，也是 `atc test` 背後的程式：

- **測試跑在你指定的 tree 上。** `atc test ID` 在任務的 worktree 裡跑；
  `atc test ID --sha SHA` 把確切的 commit 匯出到 scratch 目錄再跑。輸出存成
  log；受測程式碼如果是從別的地方 import 進來的，import 位置檢查會讓這次執行
  停下來。
- **每次執行有自己的設定。** 執行時會拿掉主機上的 workspace 設定，把專案的
  data-root 變數和暫存目錄指到 scratch 裡（見 `docs/TESTKIT.md` § Isolated
  environment）。它不是 sandbox：測試仍然用你帳號的檔案與網路權限在跑。
- **測試有分類，分階段執行。** 每個測試用 marker 標分類，先跑可平行的階段、
  再跑必須依序的階段；change-impact selection 會挑出一個變更可能影響的測試檔。
- **guard 會被做 mutation。** `atc test ID --mutants FILE` 在匯出的 commit 上
  一次改一個 guard，回報哪些 mutant 沒被測試抓到。
- **專案拿到 gate 的骨架。** 專案的 pre-push gate 和 integration verifier
  從 testkit 的骨架建起來；專案 vendor 的是這個 repository 建出來的 wheel，
  所以專案的 CI 完全不需要這份 checkout。

詳細說明在 `docs/TESTKIT.md`。

## 裡面有什麼

| 路徑 | 內容 |
| --- | --- |
| `shared/governance/` | 每個 agent 都依固定 revision 讀取的規則：`CORE.md`，加上 `INDEX.md` 依情況導向的各模組 |
| `shared/policies/` | hard deny、approval required、permission preset、escalation gate 的 JSON Schema 和範例 |
| `shared/skills/` | 跨 harness、跨 repository 共用的 skill 正本；`.claude/`、`.agents/`、`.dsh/` 裡的是從正本 render 出來的受管副本 |
| `shared/templates/` | sync 放進專案 `AGENTS.md` 的那行指標，以及寫進 `.atc/README.md` 的 bootloader |
| `shared/conformance/` | 與語言無關的 fixture，每一種工具實作都要通過 |
| `scripts/` | 不需要任何語言 runtime 的 POSIX sh 腳本：安裝與檢查 skill adapter |
| `adapters/python/` | 這些工具的 Python 參考實作 |
| `adapters/python/atc-testkit/` | `atc test` 背後的測試工具組，專案以 wheel 的形式 vendor 進去 |
| `.atc/tasks/` | 這個 repository 自己的任務紀錄 |
| `docs/` | 工具怎麼運作：`WORKFLOW.md` 從頭到尾走一遍任務流程；`LAYOUT.md`、`TASKS.md`、`TESTKIT.md`、`ENFORCEMENT.md`、`ATC_HOME.md` 是參考文件 |
| `workspace.yaml.example` | 只存在本機的對照表，記錄每個專案的 repository、worktree 和 state 各在哪裡 |

規則本身都是檔案：Markdown 寫的規則、YAML 寫的 policy、JSON Schema，再加上
git metadata。工具只是照著這些規則做事的實作，隨時可以換掉。Python 版是參考
實作，不是一定要用 Python。

## 範圍

`SCOPE.md` 說明哪些東西屬於這個 repository、接受哪些 issue。`.out-of-scope/`
記錄試過或考慮過、最後沒採用的做法，附上當時的證據。`GLOSSARY.md` 是規則裡
用到的術語定義。

## 狀態

目前版本是 0.13.0，也就是 Python adapter 的版號。
governance、policy、schema、skill、conformance fixture 和 Python 參考實作都
已經到位。release 怎麼驗證和發布，寫在 `docs/development/RELEASING.md`。

## 授權

MIT。
