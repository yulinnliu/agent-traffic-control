# Agent Traffic Control

![多個 agent，一條跑道，放行才能降落。](docs/assets/atc-banner.png)

[![Release](https://img.shields.io/github/v/release/yulinnliu/agent-traffic-control)](https://github.com/yulinnliu/agent-traffic-control/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](adapters/python/pyproject.toml)
![Works with Claude Code / Codex](https://img.shields.io/badge/works%20with-Claude%20Code%20%2F%20Codex-555.svg)

[English](README.md)

Agent Traffic Control（`atc`）是 human-in-the-loop 的 multi-agent coding
工作流程：多個 agent，一個發布出去的 `main`，沒有你放行，什麼都進不去。
你（Owner）同時讓好幾個 Claude Code 或 Codex session 在同一批 repository
上工作，每個變更一路上都要過 quality gate：reviewer session 對一個確切的
commit 下 verdict，再由專案的檢查驗過 `main` 將會得到的結果。這些 guardrail
能成立，是因為工具在執行，不是因為 agent 讀了規則：被禁止的指令在執行前就被
agent 自己的工具擋下，`atc integrate` 和 `atc push` 只有你能執行，除非你
[預先授權某幾類工作](docs/WORKFLOW.md#5-the-owner-integrates)給 coordinator 整合；
push 一律由你執行，而
`atc push` 只發布整合或 `atc sync` 記錄過的內容。它不負責啟動或分派 agent。

## 適合誰

如果你同時讓好幾個 agent session 在一個或多個 repository 上工作，成果整合前
會先審，ATC 就是為你做的。它解決的問題：

**多個 agent 在同一個 repository：**

- **大家共用一個 checkout。** 切換 branch 會把一個 agent 還沒提交的變更帶到
  另一個 agent 的 branch 上，不然就只能輪流等。`atc task create` 一個指令
  就給每個任務一份紀錄、一條 branch 和一個 worktree。
- **worktree 越堆越多。** 沒人知道哪個是誰的、哪個能刪，清理時刪掉還沒做完
  或正在用的 worktree。每個 worktree 都命名為 `<tool>+<ID>`，並以
  `<tool>:<ID>` 為理由鎖住；`atc task list -v` 列出哪些已合併又乾淨、可以
  移除；`atc task close` 會拒絕有未提交變更的 worktree；有未合併進 `main`
  的 commit 時也會拒絕，除非加 `--abandon`，把 tip 留成 tag `archive/<ID>`。
- **兩個 agent 改了同樣的檔案，到合併時才發現。** `atc task list` 會為每一對
  branch 改到同一個檔案的進行中任務印一行 `OVERLAP`。`main` 已經往前時，
  `atc integrate` 會要求把還沒發布的 branch rebase，乾淨的 rebase 會保留
  審查結果：commit 相同、patch 相同、沒有衝突。
- **agent 說測過了，其實沒測，或測的是另一個版本。** reviewer 在確切的那個
  commit 上跑專案的檢查（`atc test <ID> --candidate --sha <sha>`），審過的
  commit 之後再加的 commit 會讓整合停下。
- **agent 自己整合或 push 到 `main`。** hook 在執行前就拒絕
  （[實際被拒絕的樣子](#實際被拒絕的樣子)）。
- **session 結束或換人接手，沒人知道做到哪、決定了什麼。** 任務紀錄在 git
  裡，寫著範圍、你的決定和測試等級；`atc task resume <ID>` 會印出 worktree
  和它的 branch 落後 `main` 多少。

**多個 repository：**

- **各 repository 的 governance 和 skill 各自走樣。** `atc sync` 從同一個
  release 產生它們，commit 進每個登記的專案；`atc sync --check` 會回報走樣。
- **沒人知道哪些任務還開著、哪些還沒 push。** `atc task list --all` 列出
  每個專案的任務，`atc push --check` 列出每個 repository 會 push 什麼。

使用前要知道：

- **一次只跑一個 agent，能得到的比較少。** 任務紀錄、審查和整合檢查照樣
  適用，只是沒有別的 session 會和它衝突，其餘大多由 git 加上你自己的 review
  就能涵蓋。
- **最後一步是直接 push `main`。** 你在本機 `main` 上整合，`atc push` 再把它
  push 到 remote 的 `main`，不會開 pull request。只接受 pull request 合併的
  `main` 會拒絕這次 push。ATC 管的是 agent 成果的品質，不是團隊的流程；
  仍然允許你 push 的 host 規則可以和它並存。
- **hook 防的是 agent 犯錯，不是惡意程式。** 它讀的是每個工具呼叫的文字，
  看不到程式執行後做了什麼：出錯的指令會變成一次拒絕，但刻意繞過它的程式
  擋不住。要限制程式能做什麼，請把 agent 放在 container 或虛擬機裡跑。
- **hook 管住這台機器上每一個 agent session，不只 workspace 裡的。** 在
  workspace 資料夾和 `workspace.yaml` 的 `agent_write_roots` 所列資料夾以外的
  修改都會被拒絕，包括你的其他 checkout。要放行就把資料夾加進去，再執行
  `atc guard --reset`。
- **用其他 agent 工具時，你執行的指令照樣會擋下沒審過的內容，只是沒有
  hook。** hook 只裝給 Claude Code 和 Codex。用其他工具時，任務紀錄、審查、
  `atc integrate` 對審過的 commit 之後才加的 commit 的拒絕和它的整合檢查，
  以及 `atc push` 對沒記錄的 commit 的拒絕，都照樣成立，因為這些指令由你
  執行；少的是在呼叫執行前擋下的那一層，所以那裡的 agent 自己就能執行
  `atc integrate` 或 `git push`。承載流程的 skill 只會放進 `.claude/`、
  `.agents/` 或 `.dsh/`，工具要讀這些目錄才拿得到。

## 它保證什麼

- **agent 無法自己整合或發布成果。** 裝好 ATC 的 hook（在 Codex 還要信任它）
  之後，agent 執行 `atc integrate`、`atc push` 或往 `main` 的 `git push`，
  都會在執行前被拒絕並附上理由；`atc integrate --check` 和
  `atc push --check` 照常可以跑
  （[`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md#pretooluse-hook)）。這個 hook 是
  Claude Code 和 Codex 在每個 shell 指令和檔案修改之前執行的檢查，Claude Code
  在讀檔之前也會執行。你可以開一個例外：coordinator session
  可以整合你事先列出的幾類工作，但永遠不能 push
  （[`docs/WORKFLOW.md`](docs/WORKFLOW.md#5-the-owner-integrates)）。
- **`atc integrate` 只收你指定的 commit，而且要先通過檢查。** 它從那個確切的
  SHA 建出 `main` 將會得到的結果，這個結果通過整合檢查才移動 `main`：整合檢查
  是專案的 verifier；只改任務紀錄的範圍則是紀錄檢查。`atc push` 只發布整合或
  `atc sync` 記錄過的 commit，所以用其他方式加到 `main` 的 commit 會讓 push
  停下（[`docs/WORKFLOW.md`](docs/WORKFLOW.md#5-the-owner-integrates)）。
- **結案不會丟掉成果。** 每個 agent 在自己的 worktree 裡工作，worktree 用它的
  工具和任務鎖住。有未提交變更的 worktree，`atc task close` 會拒絕；有還沒合進
  `main` 的 commit 也會拒絕，除非加 `--abandon`，branch 的 tip 會留成 tag
  `archive/<ID>`（[`docs/TASKS.md`](docs/TASKS.md)）。

## 實際被拒絕的樣子

agent 想整合自己的任務，接著想 push 到 `main`。hook 在每個呼叫執行前就擋下：
`agent$` 是 agent 的呼叫，`hook:` 是 agent 收到的理由。

```text
agent$ atc integrate DEMO-0001 --sha 3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39
hook:  Refused: `atc integrate DEMO-0001 --sha 3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39` matches hard-deny rule `atc-integrate` (policies/hard-deny.yaml). Integration is the Owner's act; an agent runs only --check (governance GIT_WORKFLOW.md § Integrate).

agent$ git push origin HEAD:main
hook:  Refused: `git push origin HEAD:main` matches hard-deny rule `git-push-main` (policies/hard-deny.yaml). main moves only through atc integrate, and its push is the Owner's.
```

同一個 `atc integrate` 加上 `--check` 就會放行，agent 仍然可以先問自己的
branch 能不能整合。每條規則都是 `policies/hard-deny.yaml` 裡的一個條目；你在
`main` 上 commit 進去的規則，機器上每個 session 下一次呼叫時就會套用。

## 變更怎麼測試

每份任務紀錄都帶一個測試等級：只改文字用 `none`，由 atc-testkit 跑測試的
專案預設是 `standard`，改到拒絕、刪除、權限這類 guard 的用 `strict`
（[`docs/TASKS.md`](docs/TASKS.md#test-levels)，英文）。專案帶有
atc-testkit（`atc test` 背後的測試工具組）時，流程是機械式的：

- **writer 跑相關的測試。** `atc test <ID>` 跑這次變更動到的測試檔、直接
  或透過測試輔助模組 import 被改模組或被選中測試檔的測試檔，以及專案
  宣告為相依的測試。每次執行都是隔離的：拿掉主機的 workspace 設定，把資料
  目錄和暫存目錄指到一個 scratch 目錄，受測的程式碼如果不是來自受測的那份
  tree 就停下。它不是 sandbox：測試仍然有你帳號的檔案和網路存取權。
- **reviewer 測確切的那個 commit。**
  `atc test <ID> --candidate --sha <sha>` 在那個 commit 會讓 `main` 得到的
  結果上跑專案的整合檢查，`atc integrate` 也只在通過時才移動 `main`。
  `strict` 等級下，reviewer 還會一次改掉一個 guard（`--mutants`），執行結果
  會列出測試沒抓到的每一個改動。
- **跑得快，又不拖垮機器。** 可平行的測試先分給多個 worker 跑，必須依序的
  隨後再跑。worker 數會壓到可用記憶體撐得住的量，主機上每次執行都從同一個
  共用的 worker 池取用，預設是邏輯 CPU 數的四分之三，同時跑的測試會排隊，
  不會疊在一起。同樣輸入下已經通過的測試檔直接沿用，不再重跑。

atc-testkit 只支援 pytest。其他語言的專案用自己的整合檢查給
`atc integrate` 跑，任務只能用 `none` 等級。完整說明見
[`docs/TESTKIT.md`](docs/TESTKIT.md)（英文）。

## 安裝

需要 git（全域設定裡要有 `user.name` 和 `user.email`）和
[uv](https://docs.astral.sh/uv/) 0.12.5 以上版本。下面的指令請在你自己的終端機執行，而且當下
沒有 agent session 在跑：安裝會替換每個 session 的 hook 所執行的程式，hook 也會
拒絕 agent 安裝 `atc` 或 hook。

```sh
git clone https://github.com/yulinnliu/agent-traffic-control.git atc
uv tool install --python 3.12.14 agent-traffic-control
cd atc
atc init                                    # 建立 workspace.yaml 和 projects/ worktrees/ state/
atc guard --install                         # 安裝 hook，每台機器一次
```

安裝指令寫明 `--python 3.12.14`，因為 `atc` 只支援 Python 3.12，而指定到完整的
修訂版號，uv 才不會走它的 `3.12` 目錄連結；在 Windows 上，桌面版 agent 的 hook 或
shell 工具每次經由那個連結啟動，都會流失核心記憶體。

先裝好 Claude Code 或 Codex，再執行 `atc guard --install`：它只替找得到的工具寫入
hook，之後多裝一個工具，就再執行一次。

使用 Codex 的話，接著要信任 hook：開啟 `codex`，執行 `/hooks`，信任 `atc` 的
項目。在那之前 Codex 會略過它，`codex exec` 連提示都沒有，`atc doctor` 則會
警告。項目的內容或位置改變時，Codex 會再問一次。Codex session 需要的 sandbox
設定見 [`docs/WORKFLOW.md`](docs/WORKFLOW.md#codexs-sandbox)。

`atc init` 會在 `agent_write_roots` 列出 workspace 以外 agent 可以寫入的
資料夾：暫存目錄、`~/.claude`，以及存放報告和審查的 `~/.atc`。

接著在專案自己的 checkout 裡準備專案。它的 `main` 上，`AGENTS.md` 要有這兩個
章節：

```markdown
## Integration verification

- Verifier argv file: scripts/integration-verify.json

## Task records

- Task prefix: MP
```

第一個章節寫明一個檔案，裡面以 JSON 陣列放著 `atc integrate` 用來檢查結果的
指令；第二個是專案任務 ID 的字首，不能和 workspace 裡其他專案相同。要用
`atc test` 跑專案的測試，從
[`docs/TESTKIT.md`](docs/TESTKIT.md#a-minimal-project)（英文）的最小專案開始，
它已經有這兩個章節；不用的話，任務使用 `none` 等級。請在 `atc add` 之前
commit 並 push：之後 `atc push` 只發布 `atc` 記錄過的 commit。

回到 `atc` 資料夾：

```sh
atc add my-project --url <url>              # clone、提交 ATC 檔案、驗證、登記
git -C projects/my-project config core.hooksPath .githooks  # 只有用 atc-testkit 時：pre-push gate
atc doctor                                  # 主機與 workspace 檢查
```

`--url` 接受 `https://`、`ssh://` 或 `git@` 的網址。repository 就在這台機器上時，
自己 clone 到 `projects/my-project`，再執行 `atc add my-project`。`atc add` 停下
時什麼都不會登記：修好它指出的問題，把你在 `projects/my-project` 裡做的修改
commit 並 `git push`，再執行一次同樣的指令。

PyPI 上每個版本都是由對應的 release tag 建置的；clone 下來的 `main` 比已安裝的
release 新時，`atc doctor` 會說明。沒有第一個章節，`atc add` 和 `atc integrate`
會以 `VERIFICATION_SECTION_MISSING` 停下（見 governance `GIT_WORKFLOW.md`
§ Project verification section）；沒有第二個，`atc task create` 會以
`NO_DECLARATION` 停下。只想裝 skill（plugin 或直接複製）、不用 `atc` 也不裝
hook，見
[`docs/OVERVIEW.md`](docs/OVERVIEW.md#skills-without-the-workspace)（英文）。
要取消登記一個專案，在你自己的終端機執行 `atc remove my-project`，checkout 和它的
state 都會保留。不再使用 ATC 時，照
[`docs/WORKFLOW.md`](docs/WORKFLOW.md#leaving)（英文）的步驟做，第一步是先移除
hook。

## 一個任務從開始到結束

一個任務就是 `atc task create` 建出來的一份紀錄、一條 branch 和一個 worktree。
它分在幾個 agent session 裡進行：coordinator 開任務和結案，writer 改程式和
跑測試，reviewer 審確切的 commit，你（Owner）整合和 push。任何一步停下來，
`main` 都留在原處：

```mermaid
flowchart LR
    W["writer<br/>提交變更"] --> R{"reviewer<br/>對一個 commit 下 verdict"}
    R -- FAIL --> W
    R -- PASS --> O["Owner<br/>放行"]
    O --> C["自動檢查<br/>只收審過的，<br/>而且要通過"]
    C --> M[("main")]
    A["自己整合或 push 的 agent"] -- "執行前就拒絕" --x M
```

在 workspace 資料夾（也就是 clone 下來的 `atc`）啟動 coordinator，告訴它你要做
什麼：「用 atc-coordinator skill，在 my-project 開一個任務修日期解析。」它會開
任務，再啟動 writer 和 reviewer，或把各自的 brief 交給你去啟動。clone 自己的
任務清單裡，`ATC-` 開頭的任務是 ATC 的，不是你的。writer 在 `atc task create`
印出的 worktree（`worktrees/my-project/<tool>+<ID>`）裡工作，其他角色的指令都在
workspace 資料夾執行。新的 worktree 沒有執行環境：writer 先建立它
（`uv sync --locked`）。writer 要先 commit 變更再跑 `atc test`，因為
`atc task report` 只列出它所報告的那個 commit 的測試執行。

`<ID>` 是任務 ID，`<sha>` 是審過的 commit，`standard` 等級的任務指令如下。
coordinator、writer、reviewer 的那幾行在 agent session 裡執行（在一般終端機跑
`atc task create` 會以 `HARNESS_UNKNOWN` 停下）；Owner 的那幾行在你自己的
終端機執行。

```sh
atc task create "Fix the date parser" --project my-project  # coordinator：任務紀錄、branch、worktree
atc test <ID>                                               # writer，commit 之後：這次變更影響到的測試
atc task report <ID> --done "<text>"                        # writer：能不能整合？並寫出報告
atc test <ID> --lint --sha <sha>                            # reviewer：讀變更之前先跑 lint
atc test <ID> --candidate --sha <sha>                       # reviewer：在結果上跑專案的檢查
atc integrate <ID> --sha <sha>                              # Owner：移動 main
atc task close <ID>                                         # coordinator：worktree、branch、scratch
atc push my-project                                         # Owner：發布 main
```

輸出裡的 `LINT_NOT_CONFIGURED` 不是失敗，只是專案沒有 lint 階段。reviewer 會把
verdict 存成檔案，格式見
[atc-review skill](shared/skills/atc-review/references/reviewer.md#reviewer-the-verdict-block)
（英文）；整合前請自己先讀過，因為 `atc integrate` 加了 `--sha` 就不會去讀它。

session 之間的流程由 [`atc-coordinator`](shared/skills/atc-coordinator/SKILL.md)
和 [`atc-review`](shared/skills/atc-review/SKILL.md) 兩個 skill 負責；每一步可能
遇到的拒絕寫在 [`docs/WORKFLOW.md`](docs/WORKFLOW.md)。

## 指令

`atc --help` 列出所有指令，每個指令的參數用 `atc <command> --help` 查。
[`adapters/python/README.md` § Commands](adapters/python/README.md#commands)
列出每個指令的用途和參考文件；exit code、`--json`、輸出與命名見
`shared/conformance/CLI.md`。

## 延伸閱讀

[`docs/OVERVIEW.md`](docs/OVERVIEW.md)（英文）收著其餘內容：每條規則對應的
問題、skill、`atc test` 背後的測試工具組、repository 的目錄對照、不裝
workspace 只裝 skill、安裝 workspace 的更多細節，以及讓已安裝的檔案保持最新。
[`GLOSSARY.md`](GLOSSARY.md) 是規則用到的術語定義，[`SCOPE.md`](SCOPE.md)
說明哪些東西屬於這裡。[`CONTRIBUTING.md`](CONTRIBUTING.md)（英文）說明怎麼
回報問題，以及外部的變更怎麼進來。

## 狀態

目前版本是 1.0.0，也就是 Python adapter 的版號。從 1.0.0 起，`atc` 遵循
Semantic Versioning：你所依賴的指令、exit code、列出的 token 與 `--json` 欄位、
檔案格式，只會在新的 major 版本出現不相容的變更（[承諾涵蓋的範圍](shared/conformance/CLI.md#versions-and-compatibility)，英文）。
測試工具組 `atc-testkit` 仍是 0.x，minor 版本可能有不相容的變更。
每個 release 都在 Windows 和 Linux 的 CI 上測試；macOS 沒有測試過。
從 0.x 升級到 1.0.0 的步驟見 [`docs/MIGRATION.md`](docs/MIGRATION.md)（英文），
release 怎麼驗證和發布，寫在
[`docs/development/RELEASING.md`](docs/development/RELEASING.md)（英文）。

## 授權

MIT。
