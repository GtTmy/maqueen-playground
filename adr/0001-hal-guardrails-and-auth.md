# ADR 0001: 3層レジスタ隔離と HAL の AI 変更禁止ガードレール

- **ステータス**: Adopted
- **日付**: 2026-12-22

## 背景と課題

`AGENTS.md` のようなプロンプト指示だけでは、生成 AI に対して以下を**確実に強制**することができない。

1. **HAL レイヤ以外からのレジスタ直接アクセス禁止**: アプリやドライバが `*(uint32_t *)0x40003000` やインラインアセンブリ、`volatile`、マクロ等で直接ハードウェアを触ったり、アプリ層が `hal_i2c_write()` などの低レベルバス API を直呼びしたりする抜け道が残る。
2. **AI による無断の HAL レイヤ変更禁止**: AI が自分の都合で `include/hal.h` や `target/**` を書き換えたり、ガードレールスクリプトやフック自体を無効化したりするリスクがある。

## 決定事項

プロンプトではなく**ツール実行前のフック（`PreToolUse`）**、**ビルドパイプライン（`Makefile`）**、および **`pre-commit` フレームワーク（`.pre-commit-config.yaml`）** を組み合わせた多層防御を採用する。

### 1. 3層アーキテクチャと静的解析ルール

`scripts/guardrail_check.py` で以下の 3 段階検査を実行する。

1. **Lexical / Preprocessor 検査**（コメント・文字列を除去したソース）: ハードウェア系 `#pragma`（`section` / `location` / `weak` 等）、ハードウェア系 `__attribute__`（`section` / `interrupt` / `naked` / `isr`）、プラットフォーム条件コンパイル（`SIM`, `NRF52*`, `__arm__` 等）、OS/ベンダ系 `<include>`（`<stdio.h>`, `<nrf*.h>` 等）、`volatile` / `asm` を禁止。なお `<string.h>`・`<math.h>`・`__attribute__((unused))`・`#pragma once`・通常の `##` マクロ等は許可する（`##` で禁止シンボルを組み立てた場合は後段の Clang AST が展開後に検知する）。
2. **Clang JSON AST 意味解析**（`clang -std=c11 -Xclang -ast-dump=json -fsyntax-only`）: `IntegralToPointer` / `PointerToIntegral` キャスト（`volatile` なし MMIO も検知）、`volatile` 型、`GCCAsmStmt` / `MSAsmStmt` / `FileScopeAsmDecl`、ポインタを含む `union`、`.c` 内のローカル `extern` / 非 static 関数プロトタイプを禁止。さらに **Layer 3（App）** では `hal_*` / `HAL_*` 参照を純粋な時間 API（`hal_delay_ms`, `hal_delay_us`, `hal_millis`, `hal_micros`）のみに制限。
3. **オブジェクトシンボル検査（`nm -u`）**: `mode=full` 時に App 層 `.c` の未定義シンボルを検査し、禁止 `hal_*` シンボルの参照をバイナリレベルでも遮断。

| レイヤ | 対象パス | MCU MMIO / `volatile` / `asm` | `hal_i2c_*` / `hal_gpio_*` / `hal_init` | `hal_delay_*` / `hal_millis` / `hal_micros` | 変更保護 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **Layer 1: HAL** | `include/hal.h`, `include/hal_*.h`, `target/**` | 許可 | 定義元 | 定義元 | **AI 変更禁止 (`PreToolUse`)** |
| **Layer 2: Driver** | `src/maqueen_v3.c`, `src/matrix_tof.c`, `src/drivers/**`, `src/drv_*.c`（および対応ヘッダ） | **禁止** | 許可 | 許可 | 静的解析チェック |
| **Layer 3: App** | その他の `src/**`, `include/**`（デフォルト） | **禁止** | **禁止** | 許可 | 静的解析チェック |

### 2. 多層防御フロー

```mermaid
flowchart TD
    AI["AI エージェント"] --> Pre["PreToolUse Hook (.agents/hooks.json)"]
    Pre -->|"ガードレール / --no-verify"| Deny["deny (即時ブロック)"]
    Pre -->|"HAL変更 (edit/write/shell)"| Deny
    Pre -->|"src/ or include/ 編集"| AST["メモリ上プレフライト静的解析 (Lex + Clang AST)"]
    AST -->|"違反あり"| Deny
    AST -->|"OK"| Edit["ファイル書き込み / 編集"]

    Edit --> Make["make sim / make fw (check)"]
    Make --> Check["guardrail_check.py --mode full"]

    Edit --> Commit["git commit (.pre-commit-config.yaml / pre-commit)"]
    Commit --> StrictCheck["guardrail_check.py --mode full"]
    StrictCheck -->|"静的解析OK"| Done["コミット完了"]
```

### 3. HAL 保護方針

- `PreToolUse` で AI の HAL 編集・シェル変更を常に `deny` する。
- 署名・SHA-256 マニフェスト・アンロックリースは個人開発・小規模リポジトリに対して過剰と判断し、**不採用**とした。
- 人間は通常通りエディタやターミナルで `include/hal.h` や `target/**` を編集・コミットできる（`pre-commit` では 3 層静的解析のみ実行）。

## 影響・注意点

- ガードレール中核（`.agents/hooks.json`, `scripts/pre_tool_hook.py`, `.pre-commit-config.yaml`, `.git/hooks/**`）は `PreToolUse` により AI から変更できない。`scripts/guardrail_check.py` やテスト・`Makefile` は AI による編集を許可し、人間レビューで担保する。
- シェルコマンドの検査では書き込み先パスを解析し、HAL・ガードレール中核への書き込みや `pre-commit` バイパスのみを拒否する（`cat` / `grep` / `cp target/... /tmp/` / テスト実行のリダイレクト等の読み取り・無関係な書き込みは許可）。
- 新しいドライバを追加する場合は `src/drivers/` または `src/drv_*.c`（および `include/drivers/` または `include/drv_*.h`）に配置すれば自動的に Layer 2 と判定される。それ以外の `src/*.c` は fail-safe で Layer 3（App）扱いとなる。
- `scripts/test_guardrails.py` で静的解析の抜け道（非 `volatile` MMIO、インラインアセンブリ、ヘッダ経由マクロ、`union` ポインタ変換、関数ポインタ参照等）および `PreToolUse` 防御を自動検証する。
