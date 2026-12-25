# Garmin Connect MCP ↔ iOS 健身 App 共同維護交接文件（HANDOFF）

> **文件用途**：作為 `garminconnect-mcp`（MCP 端）與使用者自製 **iOS 健身 App**（App 端）之間共同維護的介面規格書、開發進度清單與交接筆記。兩邊的開發者與 AI Agent 修改共用欄位、動作對應、課表或組數格式時，請同步更新本文件與底部的「契約變更紀錄」。
>
> - **契約版本（Contract Version）**：`v1.0`
> - **最後更新日期**：`2026-12-25`
> - **MCP Repo 路徑**：`/Users/lirueibin/garminconnect-mcp`
> - **目前選定架構**：**架構二（Watch-First + MCP 訓練分析與排課）**，iOS 專屬

---

## 1. 整體架構與職責分工（架構二）

核心原則：**不要讓使用者每次練完都手動呼叫 MCP**。訓練當下直接用 Garmin 手錶操作每一組的開始/結束、看休息計時與微調次數重量；MCP 負責「讀取訓練與恢復狀態、規劃與排程課表、必要時批次修正手錶誤判的動作或組數」。

```mermaid
flowchart LR
    MCP["garminconnect-mcp\n(訓練分析 / 排課 / 動作字典 / 組數修正)"]
    GC["Garmin Connect Cloud\n(行事曆課表 & 活動紀錄)"]
    WATCH["Garmin 手錶\n(原生重訓模式操作每組開始/結束\n休息計時 / 微調次數與重量)"]
    IOS["iOS 健身 App\n(動作庫對齊 / 訓練視覺化 / 紀錄同步)"]

    MCP -- "1. 建立並排程重訓課表\n(garmin_create_and_schedule_strength_workout)" --> GC
    GC -- "2. 自動同步今日課表" --> WATCH
    WATCH -- "3. 訓練完成自動上傳活動與每組紀錄" --> GC
    GC -- "4. 讀取組數/容量/身體組成/恢復狀態\n(garmin_activity_exercise_sets 等)" --> MCP
    MCP -. "5. 僅在手錶誤判動作/漏記時\n確認後單次 PUT 修正" .-> GC
    IOS <-- "共用 JSON 契約 & Garmin 動作字典\n(本文件第 3 節)" --> MCP
    GC -. "未來可選：Connect IQ iOS SDK\n或 Apple HealthKit 基礎摘要" .-> IOS
```

| 元件 | 核心職責 | 不負責 / 邊界 |
| --- | --- | --- |
| **garminconnect-mcp** | 讀取所有運動（含重訓）活動與每組細節、身體組成、恢復指標；查詢 Garmin 官方 1,527 種動作字典；建立/排程結構化重訓與跑步課表；在明確 `confirmed=true` 後修正單一活動的 `exerciseSets` | 不直接推送藍牙封包到手錶（交給 Garmin Connect 自動同步）；不提供背景排程服務或公開 SaaS API |
| **Garmin 手錶** | 接收行事曆排好的重訓課表；訓練當下顯示目前動作、目標次數/重量、休息倒數計時器；用實體鍵操作每組開始/結束並直接微調次數與重量；完訓自動回傳 Garmin Connect | 自由重訓（未排課表）時自動偵測動作名稱容易誤判，因此**先排課表再用手錶跑課表**可大幅消除誤判 |
| **iOS 健身 App** | 維護個人訓練歷史/課表介面、對齊 Garmin 動作代碼、管理個人進度與重量曲線；未來可視需求整合 HealthKit 或 Connect IQ iOS SDK | 不需要自行維護非官方 Garmin 登入/Token（除非未來獨立串接） |

---

## 2. 本次在 `garminconnect-mcp` 已完成的功能清單

目前 MCP 伺服器共有 **47 個註冊工具**（36 個安全唯讀/離線預覽工具在 `.codex/config.toml` 設為 `auto`，11 個原始個資與寫入/刪除工具維持 `prompt` 確認）。

### 2.1 新增的 9 個健身與身體組成工具

| 工具名稱 | 模式 | Codex 授權 | 說明 |
| --- | --- | --- | --- |
| `garmin_activities_by_date` | 唯讀 | `auto` | 查詢任意運動（最多 120 天），支援 `activity_type="strength_training"` / `"strength"` / `"running"` / `"cycling"` / `null`（全部）。內部會把重訓自動對應到 Garmin 的 `fitness_equipment` 參數再做精準過濾。 |
| `garmin_activity_exercise_sets` | 唯讀 | `auto` | 讀取單一重訓活動的完整每組明細：自動將 Garmin 公克轉為 `weight_kg`、計算每組與總訓練量 `volume_kg`、彙整各動作 `exercises_performed`（組數/總次數/最大重量/總容量），並移除空的原始速度/ROM 雜訊。 |
| `garmin_body_composition` | 唯讀 | `auto` | 查詢身體組成（最多 120 天）：自動把體重、肌肉量、骨量從公克轉為公斤（`weight_kg`、`muscle_mass_kg`、`bone_mass_kg`），保留體脂率/水分/BMI/內臟脂肪/代謝年齡，移除帳號與樣本 ID。 |
| `garmin_search_strength_exercises` | 離線唯讀 | `auto` | 離線搜尋 Garmin 官方 **47 個分類、1,527 個重訓動作**（支援關鍵字與 `category` 篩選；空查詢會回傳全部 47 個合法 `category`）。不呼叫網路。 |
| `garmin_preview_strength_workout` | 離線唯讀 | `auto` | 離線驗證並預覽結構化重訓課表，檢查動作代碼合法性、展開所有 repeat 組數並計算預估總次數與 `estimated_volume_kg`。 |
| `garmin_preview_create_and_schedule_strength_workout` | 離線唯讀 | `auto` | 離線預覽「建立重訓課表 + 排程到指定 `YYYY-MM-DD` 日期」。 |
| `garmin_create_strength_workout` | 寫入（需確認） | `prompt` | 預設 `confirmed=false` 完全離線預覽；`confirmed=true` 單次建立一張重訓課表模板（不排程、不重試、防 HTTP 401 重送）。 |
| `garmin_create_and_schedule_strength_workout` | 寫入（需確認） | `prompt` | 預設 `confirmed=false` 完全離線預覽；`confirmed=true` 建立一張重訓課表並排程到 Garmin 行事曆（自動同步到已配對的 Garmin 手錶）。 |
| `garmin_update_activity_exercise_sets` | 寫入（需確認） | `prompt` | 預設 `confirmed=false` 會先讀取活動現有組數並回傳「修改前 vs 修改後」摘要對照；`confirmed=true` 執行單次 PUT 覆寫該活動的全部組數（附單次寫入與 401 重送鎖）。 |

### 2.2 現有工具同步升級項目

- **活動摘要 (`NormalizedActivity`)**：`garmin_recent_activities`、`garmin_activity`、`garmin_activities_by_date` 均新增 `total_sets`、`active_sets`、`total_reps` 三個欄位（非重訓活動為 `null`）。
- **課表詳情 (`garmin_workout_detail`)**：原本僅支援跑步時間/距離/心率/配速步驟，現在同時支援解析重訓步驟的 `step_type: "exercise"`、`duration_type: "reps"`、`category`、`exercise_name` 與 `weight_kg`（自動由 Garmin 公克換算）。
- **寫入安全保護**：`garminconnect==0.3.11` 的 `set_activity_exercise_sets` 已納入單元測試原始碼稽核（確認僅執行一次 `self.client.put`），並共用全域 `_WRITE_GUARD` 鎖與 HTTP-401 replay 阻斷機制。

---

## 3. 共用資料契約（MCP ↔ iOS App）

iOS App 端若採用以下完全一致的欄位命名、單位與動作代碼，即可與 MCP 的輸出/輸入無縫互通，無需再做額外轉譯層。

### 3.1 單位與基本規則（務必嚴格遵守）

| 欄位語意 | 標準欄位名稱 | 型別 | 單位 / 格式 | Garmin 底層陷阱提醒 |
| --- | --- | --- | --- | --- |
| 重量 | `weight_kg` | `Double?` | 公斤（kg，小數點後 2 位） | Garmin API 的重訓重量與體重底層皆存**公克（grams）**（`weight_kg * 1000.0`），徒手或未填為 `null` 或 `-1.0`。MCP 邊界已自動轉換，**App 端一律只處理 `weight_kg`**。 |
| 訓練量 | `volume_kg` / `total_volume_kg` | `Double?` | `weight_kg * reps` | 徒手動作（`weight_kg == null`）時容量為 `null`，不會假裝成 `0`。 |
| 時間 | `duration_s` | `Double?` | 秒（seconds） | 一律以秒為單位（例如休息 90 秒為 `90.0`）。 |
| 次數 | `reps` / `repetition_count` | `Int?` | 次（整數，`>= 0`） | 課表目標用 `reps`（`1..500`）；完訓紀錄用 `repetition_count`（`0..500`）。 |
| 日期 | `scheduled_date` / `date` | `String` | 嚴格 `YYYY-MM-DD` | 僅表示日曆日期，不含時區。 |
| 時間戳 | `start_time_utc` | `String?` | ISO 8601 UTC（`...Z`） | 範例：`2030-05-01T10:00:00Z`。 |

### 3.2 Garmin 官方動作字典對齊（47 分類 / 1,527 動作）

Garmin 重訓課表與 `exerciseSets` 皆使用 `(category, exercise_name)` 雙鍵（全大寫英文底線）。其中 `category` 必填，`exercise_name` 可選（若省略，手錶只顯示大分類名稱）。

#### 常見重訓動作對照速查（已從 `garminconnect.exercises` 實測驗證）

| 常見動作（中文） | Garmin `category` | Garmin `exercise_name` |
| --- | --- | --- |
| 槓鈴平板臥推 | `BENCH_PRESS` | `BARBELL_BENCH_PRESS` |
| 上斜啞鈴臥推 | `BENCH_PRESS` | `INCLINE_DUMBBELL_BENCH_PRESS` |
| 槓鈴背蹲舉 | `SQUAT` | `BARBELL_BACK_SQUAT` |
| 傳統槓鈴硬舉 | `DEADLIFT` | `BARBELL_DEADLIFT` |
| 羅馬尼亞硬舉 (RDL) | `DEADLIFT` | `ROMANIAN_DEADLIFT` |
| 槓鈴俯身划船 | `ROW` | `BENT_OVER_ROW_WITH_BARBELL` |
| 坐姿滑輪划船 | `ROW` | `SEATED_CABLE_ROW` |
| 窄握滑輪下拉 | `PULL_UP` | `CLOSE_GRIP_LAT_PULLDOWN` |
| 彈力帶輔助引體向上 | `PULL_UP` | `BAND_ASSISTED_PULL_UP` |
| 阿諾肩推 | `SHOULDER_PRESS` | `ARNOLD_PRESS` |
| 交替啞鈴肩推 | `SHOULDER_PRESS` | `ALTERNATING_DUMBBELL_SHOULDER_PRESS` |
| 交替啞鈴二頭彎舉 | `CURL` | `ALTERNATING_DUMBBELL_BICEPS_CURL` |
| 繩索三頭下壓 | `TRICEPS_EXTENSION` | `ROPE_PRESSDOWN` |

> **給 iOS App 匯出完整離線字典 JSON 的指令**（可在 MCP repo 根目錄執行，產生一份不含任何個資的靜態動作清單放進 iOS App Bundle）：
> ```bash
> .venv/bin/python -c "import json; from garminconnect import exercises; print(json.dumps({'categories': list(exercises.CATEGORIES), 'exercises': [{'display_name': e['name'], 'category': e['category'], 'exercise_name': e['exercise']} for e in exercises.EXERCISES]}, ensure_ascii=False, indent=2))" > /tmp/garmin_exercises_catalog.json
> ```

### 3.3 結構化重訓課表格式（`StrengthWorkoutDefinition`）

此 JSON 格式可直接餵給 `garmin_preview_strength_workout`、`garmin_create_strength_workout` 與 `garmin_create_and_schedule_strength_workout`：

```json
{
  "sport_type": "strength_training",
  "name": "Upper Push Day A",
  "description": "4x8 bench press + 3x10 shoulder press",
  "steps": [
    {
      "step_type": "warmup",
      "duration": { "duration_type": "time", "duration_s": 300 }
    },
    {
      "step_type": "repeat",
      "repeat_count": 4,
      "steps": [
        {
          "step_type": "exercise",
          "category": "BENCH_PRESS",
          "exercise_name": "BARBELL_BENCH_PRESS",
          "duration": { "duration_type": "reps", "reps": 8 },
          "weight_kg": 65.0,
          "notes": "2s eccentric"
        },
        {
          "step_type": "rest",
          "duration": { "duration_type": "time", "duration_s": 120 }
        }
      ]
    },
    {
      "step_type": "cooldown",
      "duration": { "duration_type": "open" }
    }
  ]
}
```

**驗證上限（MCP 端強制檢查，iOS App 端建議同步遵守）**：
- `name`：1–80 字元，不可含前後空白或控制字元
- `step_type`：`"warmup" | "exercise" | "rest" | "cooldown" | "repeat"`
- `duration_type`：`"reps"`（僅限 `exercise`，`1..500`）、`"time"`（`duration_s > 0`，`<= 86400`）、`"open"`（按手錶 Lap 鍵結束該組）
- `weight_kg`：可選，`> 0` 且 `<= 1000.0`（徒手請省略或設 `null`）
- `repeat_count`：`2..50`，最多巢狀 2 層，結構步驟 `<= 100`，展開總步驟 `<= 150`

### 3.4 完訓組數讀取與回寫修正格式

#### 讀取回傳（`garmin_activity_exercise_sets`）

```json
{
  "activity_id": "9000000301",
  "total_set_count": 4,
  "active_set_count": 3,
  "rest_set_count": 1,
  "total_reps": 24,
  "total_volume_kg": 1440.0,
  "exercises_performed": [
    {
      "category": "BENCH_PRESS",
      "exercise_name": "BARBELL_BENCH_PRESS",
      "active_sets": 3,
      "total_reps": 24,
      "max_weight_kg": 60.0,
      "total_volume_kg": 1440.0
    }
  ],
  "sets": [
    {
      "set_index": 1,
      "set_type": "active",
      "category": "BENCH_PRESS",
      "exercise_name": "BARBELL_BENCH_PRESS",
      "repetition_count": 8,
      "weight_kg": 60.0,
      "duration_s": 38.5,
      "start_time_utc": "2030-05-01T10:00:00Z",
      "volume_kg": 480.0
    },
    {
      "set_index": 2,
      "set_type": "rest",
      "category": null,
      "exercise_name": null,
      "repetition_count": null,
      "weight_kg": null,
      "duration_s": 90.0,
      "start_time_utc": "2030-05-01T10:00:40Z",
      "volume_kg": null
    }
  ]
}
```

#### 回寫修正輸入（`garmin_update_activity_exercise_sets`）

> ⚠️ **重要（Replace-All 語意）**：Garmin 的 `PUT /exerciseSets` 會**整批取代**該活動原本的所有組數（不是 patch 單一組）。因此每次回寫都必須傳入「完整的有序 `sets` 陣列」（最多 200 組），並先以預設 `confirmed=false` 預覽修改前後差異。

```json
[
  {
    "set_type": "active",
    "category": "BENCH_PRESS",
    "exercise_name": "BARBELL_BENCH_PRESS",
    "repetition_count": 8,
    "weight_kg": 60.0,
    "duration_s": 38.5
  },
  {
    "set_type": "rest",
    "duration_s": 90.0
  }
]
```

### 3.5 iOS Swift `Codable` 參考模型

可直接貼進 iOS App 專案作為交換層型別：

```swift
struct StrengthDuration: Codable, Equatable {
    enum DurationType: String, Codable { case reps, time, open }
    let duration_type: DurationType
    let reps: Int?
    let duration_s: Double?
}

struct StrengthStep: Codable, Equatable {
    enum StepType: String, Codable { case warmup, exercise, rest, cooldown, repeat }
    let step_type: StepType
    let category: String?
    let exercise_name: String?
    let duration: StrengthDuration?
    let weight_kg: Double?
    let notes: String?
    let repeat_count: Int?
    let steps: [StrengthStep]?
}

struct StrengthWorkoutDefinition: Codable, Equatable {
    let sport_type: String // "strength_training"
    let name: String
    let description: String?
    let steps: [StrengthStep]
}

struct ExerciseSetUpdateItem: Codable, Equatable {
    enum SetType: String, Codable { case active, rest }
    let set_type: SetType
    let category: String?
    let exercise_name: String?
    let repetition_count: Int?
    let weight_kg: Double?
    let duration_s: Double?
}
```

---

## 4. iOS App 端需要新增的項目（實作路線圖）

### Phase A：資料層對齊（立即可做，零硬體門檻）

1. **動作模型加上 Garmin 對應鍵**：
   - 在 iOS App 的 `Exercise` 資料表中新增可選欄位：`garminCategory: String?` 與 `garminExerciseName: String?`。
   - 用第 3.2 節指令匯出 `garmin_exercises_catalog.json` 打包進 App Bundle，讓使用者建動作或編輯動作時可直接搜尋並綁定 Garmin 官方動作代碼。
2. **支援標準課表 / 組數 JSON 匯入與匯出**：
   - 課表匯出為 `StrengthWorkoutDefinition` JSON → 可直接請 MCP 排進 Garmin 行事曆。
   - 完訓組數支援匯出為 `ExerciseSetUpdateItem[]` JSON → 若手錶漏按或誤判，可直接用 MCP 一次修正 Garmin Connect 紀錄。
   - 支援匯入 MCP 的 `NormalizedActivityExerciseSets` JSON，讓 App 可以顯示 Garmin 訓練紀錄。
3. **釐清 Apple HealthKit 的邊界**：
   - Garmin Connect 寫入 Apple Health 的 `HKWorkout` **只包含**運動類型（`.traditionalStrengthTraining`）、起訖時間、總卡路里與心率曲線，**完全不包含**每組動作名稱、次數與重量。
   - 因此 iOS App 可用 HealthKit 做「偵測到有一筆新重訓完成 / 顯示心率與時長」，但**詳細的動作、次數、重量與容量**必須來自 App 自身紀錄或 Garmin Connect / MCP。

### Phase B：Garmin 手錶互動策略（演進順序建議）

| 階段 | 做法 | 體驗 | 開發成本 |
| --- | --- | --- | --- |
| **階段 2A（建議優先落地）** | **MCP 排課 → Garmin 原生手錶重訓模式** | 手錶自動收到今日課表；每組按鍵開始/結束、顯示目標動作與休息倒數、每組結束直接微調次數與重量；完訓自動同步回 Garmin Connect，MCP 隨時分析。**不需要每次手動叫 MCP**。 | **極低**（MCP 端已全部就緒，馬上可實測） |
| **階段 2B（進階自訂手錶控制）** | **Garmin Connect IQ Device App (Monkey C) + `ConnectIQ iOS SDK`** | 若覺得 Garmin 原生重訓 UI 調整重量/次數按鍵太繁瑣，或想跟自製 iOS App 畫面即時雙向同步（例如手機改重量手錶立刻變、手錶按完一組手機自動記帳並跳休息倒數），再開發一支輕量 Connect IQ App 透過藍牙與 iOS App 交換 `AppMessage`。 | **中高**（需 Garmin Connect IQ SDK / Monkey C + 實體手錶測試；且 iOS 端依賴 Garmin Connect App 在背景中繼藍牙） |

> 💡 **階段 2B 技術提示（給 iOS Agent 預先規劃架構用）**：
> - Connect IQ iOS SDK（`ConnectIQ.xcframework`）傳輸的是輕量 Dictionary/Array 訊息，建議從一開始就把 `AppMessage` payload 的欄位名直接對齊本文件第 3 節（例如 `set_index`、`category`、`exercise_name`、`reps`、`weight_kg`、`rest_s`、`state`），並以「每次一組完成事件（delta）」傳遞而非整包歷史紀錄，避免超過手錶記憶體與 BLE 單包上限。

---

## 5. 雙邊共同維護清單（Shared Handoff Checklist）

### MCP 端（`garminconnect-mcp`）

- [x] **Phase 1 — 讀取與分析基礎**：`garmin_activities_by_date`、`garmin_activity_exercise_sets`、`garmin_body_composition`、`NormalizedActivity` 組數欄位、`garmin_workout_detail` 重訓步驟解析
- [x] **Phase 2 — 課表與安全寫入**：`garmin_search_strength_exercises`、`garmin_preview_strength_workout`、`garmin_create_strength_workout`、`garmin_preview_create_and_schedule_strength_workout`、`garmin_create_and_schedule_strength_workout`、`garmin_update_activity_exercise_sets`
- [ ] **Phase 2 實體手錶驗證（需使用者手動確認）**：用 `garmin_create_and_schedule_strength_workout` 排一張測試重訓課表到 Garmin Connect，確認 Garmin 手錶同步後能正常顯示動作、次數、目標重量（kg）與休息倒數
- [ ] **Phase 3（未來可擴充）**：重訓週報彙整工具（週總組數、各肌群/動作容量與最大重量趨勢、漸進超負荷追蹤）
- [ ] **Phase 3（未來可擴充）**：跑步 + 重訓混合週訓練負荷與課表建議（避免重腿日後一天排高強度間歇/長跑）

### iOS 健身 App 端（待 App 端開發者 / Agent 接手更新）

- [ ] 匯出並打包 `garmin_exercises_catalog.json` 至 iOS App Bundle
- [ ] 在 App 動作模型加入 `garminCategory`、`garminExerciseName` 欄位與搜尋對應 UI
- [ ] 加入 `StrengthWorkoutDefinition` 與 `ExerciseSetUpdateItem[]` Swift `Codable` 模型及 JSON 匯入/匯出
- [ ] 實作階段 2A 端對端驗證：MCP 排課 → Garmin 手錶實練 → MCP `garmin_activity_exercise_sets` 讀回檢查容量與動作正確率
- [ ] （視階段 2A 體驗決定）評估是否啟動階段 2B：Connect IQ Device App + `ConnectIQ iOS SDK` 雙向即時同步

---

## 6. 契約變更紀錄（Contract Change Log）

| 版本 | 日期 | 修改端 | 變更內容 |
| --- | --- | --- | --- |
| `v1.0` | `2026-12-25` | `garminconnect-mcp` | 初版建立：完成 9 個重訓/身體組成 MCP 工具、定義 `StrengthWorkoutDefinition` / `NormalizedActivityExerciseSets` / `ExerciseSetUpdateItem` 共用契約與 Swift 參考型別、列出 iOS App 階段 2A/2B 整合路線。 |
