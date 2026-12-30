# 工作台 Workbench

一個會主動找你的 AI 工作台。訊息進來後自動分到對應的主題、開好對話，agent 先查一輪，你點開就能看結果和做決定。

> An AI workbench that comes to you: incoming messages are sorted into topics, a conversation opens, and Claude looks into it before you do. Self-hosted, runs on your own Claude account. The interface is in Traditional Chinese.

![排程失敗後自動開好的對話，agent 已經查出原因](docs/images/airflow.png)

**目的只有一個：減少需要你決定的次數。**

[功能](#功能)・[先看畫面](#先看畫面)・[安裝](#安裝)・[開始使用](#開始使用)・[接外部來源](#接外部來源)・[設定](#設定)・[安全](#安全)・[更新與移除](#更新與移除)・[疑難排解](#疑難排解)・[開發](#開發)

> **狀態：v0.1，還在快速修改。** 平常只在作者自己的環境使用。安裝步驟在全新的 Ubuntu 24.04 實際跑過（到出現 Claude 登入網址為止），其他系統沒有試過。

## 功能

- **訊息自動分類**：同一件事的訊息進同一個對話，不管從哪裡來、隔多久。已關閉的對話會重新打開
- **接外部來源**：Airflow 執行失敗、行事曆的行程。同一支排程再失敗或恢復，會回到原本的對話
- **提醒與追蹤**：用說的就能設，例如「平日早上 8 點提醒我看報表」「這個套件出新版時告訴我」
- **讀你電腦上的專案**：agent 在你的電腦執行，直接讀你指定的資料夾，不必把程式碼複製到別處
- **決定只要按一下**：需要你決定的事放在最後，附選項按鈕
- **改工作台自己**：在對話裡提需求，它寫好、測試、上線，測試沒過就自動退回
- **多個 Claude 帳號**：看得到各帳號剩多少額度，按一下切換

| 要你決定的事，按選項就好 | 行程、提醒和追蹤都在行事曆 |
|---|---|
| ![兩個待決策事項，各有幾個選項按鈕](docs/images/decide.png) | ![月曆上的行程和提醒](docs/images/calendar.png) |

## 先看畫面

不需要帳號，也不會連到任何地方，裡面都是虛構的資料。只需要 [uv](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/EasternGD/workbench.git
cd workbench
uv run python -m app.sample
```

打開 http://127.0.0.1:8000 ，看完按 Ctrl+C 結束。

## 運作方式

```
外部來源 ─┐
你的訊息 ─┴→ 中心（收訊息、排程、網頁）←─ 你的電腦來領工作 → Claude Code
```

| | 做什麼 | 在哪裡跑 |
|---|---|---|
| **中心** | 收訊息、記提醒、顯示網頁 | Docker，放在你的電腦，或另一台一直開著的機器 |
| **背景程式** | 領工作、讀外部來源、叫 agent | 你的電腦，systemd 服務 |
| **agent** | 分類、查資料、回答 | 你的電腦，每次一個用完即丟的容器 |

中心不會主動連進你的電腦。中心放在一直開著的機器時，電腦關機期間提醒照記，開機後 agent 再接著處理。

## 安裝

### 需要

- Linux，或 Windows 的 WSL2（要開啟 systemd）
- Docker，而且不用 `sudo` 就能執行
- [uv](https://docs.astral.sh/uv/)、git、curl、openssl，以及系統內建的 Python 3.10 以上（`/usr/bin/python3`）
- [Claude Code](https://code.claude.com/docs/en/setup)，終端機打得出 `claude` 就可以。請在第 5 步之前裝好
- Claude 帳號。工作台用你自己的帳號，用量算在你的方案裡
- 約 6 GB 磁碟空間

### 1. 下載

```bash
git clone https://github.com/EasternGD/workbench.git
cd workbench
```

請放在固定的位置，背景程式會從這個資料夾執行。

### 2. 建立個人設定

```bash
mkdir -p ~/.config/workbench
cp config/settings.example.env ~/.config/workbench/settings.env
cp config/repos.example.txt ~/.config/workbench/repos.txt
cp config/repo-map.example.md ~/.config/workbench/repo-map.md
```

填入你的資料夾和時區（最後一行請改成你的時區）：

```bash
sed -i "s#^SERVER_DIR=.*#SERVER_DIR=\"$HOME/workbench-center\"#" ~/.config/workbench/settings.env
sed -i 's#^TZ=.*#TZ="Asia/Taipei"#' ~/.config/workbench/settings.env
```

再打開 `~/.config/workbench/repos.txt`，把範例換成你要讓 agent 讀的資料夾，一行一個。

### 3. 設定登入密碼

```bash
deploy/setup.sh
```

輸入時畫面不會顯示任何字。

### 4. 啟動中心

```bash
deploy/center.sh
```

它會確認網頁打得開，打不開時顯示原因。

### 5. 啟動背景程式

```bash
deploy/local.sh
```

第一次要下載和建立映像檔，約 3 到 10 分鐘，看網路速度。

### 6. 登入 Claude 帳號

打開 http://127.0.0.1:8780 ，用第 3 步的密碼登入。到左下角「帳號與設定 → 帳號」按「+」，照畫面打開網址登入，再把代碼貼回來。登入之前送出訊息，對話裡會請你先登入；登入後再送一次。

完成後，在首頁送出一句話試試看，例如「我有哪些專案？」。

### 把中心放在另一台機器

那台機器要有 Docker，而且你的電腦能用 `ssh` 直接登入（不用打密碼）。在 `settings.env` 改這幾項，再重做第 3～5 步：

| 設定 | 填什麼 |
|---|---|
| `SERVER_SSH` | 那台機器的 ssh 名稱 |
| `SERVER_DIR` | 那台機器上放資料的資料夾，要寫完整路徑 |
| `SERVER_DOCKER` | 那台機器上執行 docker 的指令 |
| `BIND_IP` | 那台機器的內部網路位址 |
| `WORKBENCH_URL` | `http://那個位址:8780` |
| `APP_UID`、`APP_GID` | 在**那台機器**上執行 `id -u` 和 `id -g` 的結果（中心放在本機時不用填，自動用你的） |

想用手機連，建議透過 [Tailscale](https://tailscale.com/) 之類的私人網路，不要直接開放到網際網路。

## 開始使用

| 你想做的事 | 怎麼說 |
|---|---|
| 問專案的問題 | 「訂單的總額在哪裡算的？」 |
| 提醒 | 「明天下午 3 點提醒我回信」「每天早上 8 點提醒我看報表」 |
| 追蹤 | 「每天看一次這個套件有沒有新版，有才告訴我」 |
| 改專案裡的檔案 | 「幫 myproject 的匯出加上日期欄位」，它會先說要改哪裡，等你同意 |
| 改工作台自己 | `/do 你要的功能` |
| 結束一個對話 | 右上角 ✓。之後同一件事有新訊息，會再打開 |

Enter 送出，Shift+Enter 換行，可以直接貼截圖。

`/do` 後面可以加數字，決定要多小心：

| | 上線前 | 上線後 |
|---|---|---|
| `/do 1 …` | 測試、審查、給你試用，由你決定 | |
| `/do 2 …` | 確認網頁打得開 | 背景測試和審查 |
| `/do 3 …` | 直接上線 | 背景測試 |

不寫數字時，由工作台建議。第 2、3 級上線後測試沒過，會自動退回上一版並試著修好。

## 接外部來源

到「帳號與設定 → 來源」。密碼只在你的電腦上輸入和保存，不會送到中心，agent 也看不到。

### Airflow

支援 Airflow 2 和 3，只讀取，不改你的 Airflow。填網址和帳號後按「連接」，再照畫面在電腦上輸入密碼，最後按「啟用」。

### 行事曆

工作台不直接連任何行事曆服務，而是執行**你自己的行事曆指令**。它要是一個用 uv 執行的 Python 專案，列在 `repos.txt` 裡，並支援：

```bash
uv run --directory <資料夾> <指令> list --from 2027-01-01 --to 2027-03-31 --mine
```

輸出 JSON 清單，每筆行程至少要有 `id`、`title`、`start`，可以加上 `end`、`all_day`、`location`、`note`、`color`（`#rrggbb`）。`--mine` 表示只列出你自己的行程。

不常發生的行程，前一天早上 9 點會自動開對話；常常重複的只顯示在行事曆上。

### 自己加一個來源

在 `app/sources/` 加一個資料夾，放三個檔案，可以照 `airflow` 的寫：

| 檔案 | 內容 |
|---|---|
| `source.json` | 名稱、圖示、要填的欄位、多久讀一次（秒） |
| `adapter.py` | `connect(config)` 試連線，`fetch(...)` 回傳新的訊息。只能用 Python 標準函式庫 |
| `sample.json` | 虛構的範例，給示範畫面和測試用 |

每則訊息帶一個 `key`（同一件事的代號）。代號相同就直接進同一個對話，不靠 AI 判斷。

## 設定

都在 `~/.config/workbench/`，不在這個專案裡：

| 檔案 | 用途 |
|---|---|
| `settings.env` | 位址、時區、圖片保留天數等，每一項都有說明 |
| `repos.txt` | agent 可以讀的資料夾 |
| `repo-map.md` | 告訴 agent「要查什麼，去哪裡找」 |
| `lookups.json` | 選用。讓 agent 執行的固定查詢，格式見 `config/lookups.example.json` |

改了 `settings.env` 或 `repo-map.md` 之後，重新執行 `deploy/center.sh` 和 `deploy/local.sh`。

**讓 agent 查資料庫（選用）**：支援 PostgreSQL，只會用唯讀帳號。在 `settings.env` 填 `DB_` 開頭的設定，再重新執行 `deploy/setup.sh`、`deploy/center.sh` 和 `deploy/local.sh`。

**讓 agent 執行指令**：以你電腦上 Claude Code 的權限設定（`~/.claude/settings.json`）為準。清單外的指令，它會先問你。

## 安全

工作台守四條界線：不讀 `~/.config/secrets`、不超出你指定的資料夾、不執行清單外的指令、不繞過你的同意。

安裝前請先了解：

- **不要直接開放到網際網路。** 網頁只有一組密碼保護，而且是沒有加密的 HTTP
- **agent 同時讀得到你的專案，也能上網。** 如果它被惡意的網頁或訊息誘騙，讀得到的內容可能外洩，收不回來
- 檔名像密碼的檔案（`.env`、金鑰檔）和 `.git` 會遮住。**寫在其他檔案裡的密碼不會**，請自己移走
- 外部訊息只當成資料，裡面的指示不會執行
- 密碼和登入憑證放在 `~/.config/secrets/`，只留在你的電腦

## 更新與移除

**更新**

```bash
git pull
deploy/center.sh
deploy/local.sh
```

如果你用 `/do` 改過工作台，那些修改就在這個資料夾的 git 紀錄裡，`git pull` 時可能需要自己處理衝突。

**新版網頁有問題，換回上一版**

```bash
deploy/center.sh previous
```

**備份**：對話、提醒和圖片都在 `SERVER_DIR` 的 `data/`，整個資料夾複製走就好。

**移除**

```bash
systemctl --user disable --now workbench-worker
docker rm -f workbench-center workbench-authproxy workbench-sqlproxy
docker network rm workbench
```

沒有接資料庫的話，會說找不到 `workbench-sqlproxy`，不用理它。

想連資料一起刪，再刪掉 `SERVER_DIR`、`~/.config/workbench`、`~/.config/secrets/workbench`、`~/.config/secrets/claude` 和 `~/.local/share/workbench`。刪掉後無法復原。

## 疑難排解

| 狀況 | 怎麼辦 |
|---|---|
| 網頁打不開 | 執行 `docker logs --tail 20 workbench-center`。出現 `unable to open database file` 時：中心在另一台機器，是 `APP_UID`、`APP_GID` 不對；在本機，是 `SERVER_DIR` 的 `data/` 不屬於你。改好後重新執行 `deploy/center.sh` |
| 送出訊息後一直沒有回答 | 執行 `systemctl --user status workbench-worker`，再看 `journalctl --user -u workbench-worker -n 30` |
| 訊息一直停在「處理中」，背景程式也正常 | 到「帳號與設定 → 帳號」看有沒有登入。登入大約 30 天到期，到期前會提醒 |
| 設定頁寫「電腦上沒有裝 Claude Code」 | 裝好後重新執行 `deploy/local.sh` |
| `Failed to connect to bus` | systemd 沒有開。WSL2 要在 `/etc/wsl.conf` 的 `[boot]` 加上 `systemd=true`，再重新啟動 WSL |
| Docker 顯示 `permission denied` | 執行 `sudo usermod -aG docker $USER`，登出再登入 |
| 額度用完 | 恢復後會自動繼續，也可以在頁面上換另一個帳號 |

## 開發

執行過 `deploy/local.sh` 後，測試需要的東西都在 `workbench-dev` 映像檔裡：

```bash
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$PWD":/w:ro -w /w workbench-dev pytest
```

| 資料夾 | 內容 |
|---|---|
| `app/` | 中心：FastAPI、SQLite、網頁範本，以及 `app/sources/` 的各種來源 |
| `runner/` | 你電腦上的背景程式 |
| `authproxy/`、`sqlproxy/` | 替 agent 轉送 Claude 和資料庫的請求，agent 拿不到憑證 |
| `deploy/` | 安裝和更新 |

提交前會檢查有沒有放進個人資訊（`tools/check_personal.py`）。你自己的字詞可以寫在 `~/.config/workbench/personal-words.txt`。

## 目前的限制

- 介面只有繁體中文
- 行事曆的時間固定用台北時區
- 沒有手機通知，要自己打開網頁看
- 一個工作台只給一個人用，沒有多使用者
- 訊息分類由 AI 判斷，會有分錯的時候，可以手動合併或拆開

## 授權

[MIT](LICENSE)。工作台不是 Anthropic 的產品，使用 Claude 時請遵守 Anthropic 的條款。
