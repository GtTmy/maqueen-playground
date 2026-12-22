# maqueen-playground

**DFRobot Maqueen Plus V3 + micro:bit V2 (nRF52833)** 向けのベアメタル制御ファームウェアと、同じアプリケーションコードを PC 上でそのまま動かせる物理・I2C シミュレータを兼ねた C 言語リポジトリです。

ハードウェア抽象化層（`include/hal.h`）を介して、プラットフォーム非依存の共通コード（`src/`）を実機ファームウェアと PC シミュレータの両方で動作させる構成になっています。

## 動作内容（`src/app_main.c`）

20ms 周期のメインループで、**障害物停止付きのライントレース走行**を行います。

1. **障害物検知・自動停止**
   - マトリクス ToF レーザー測距センサー（SEN0628）で前方を監視し、`200mm` 未満に障害物があればモーターを即時停止してヘッドライトを**赤色**に点灯します。
2. **5ch センサーによる比例制御ライントレース**
   - 車体底面の 5 チャンネルラインセンサー（左2・左1・中央・右1・右2）の反応位置に `{-2, -1, 0, +1, +2}` の重みを付けて誤差を計算し、左右モーターの PWM 出力を増減させて黒線に沿って走行します。
   - 走行状態に応じて RGB ヘッドライトの色を切り替えます：
     - **直進中**: 両側 **緑色**
     - **カーブ旋回中**: 曲がる方向の片側を **水色（シアン）** 点灯
     - **ライン見失い時**: 両側 **黄色** に点灯し、その場で超信地旋回して黒線を探索

## ディレクトリ構成

- `include/`
  - `hal.h`: ハードウェア抽象化層（I2C / GPIO / タイマー）のインタフェース
  - `maqueen_v3.h`: Maqueen Plus V3 ドライバヘッダ
  - `matrix_tof.h`: Matrix ToF センサー（SEN0628）ドライバヘッダ
- `src/`（プラットフォーム非依存）
  - `app_main.c`: メインの走行制御ロジック
  - `maqueen_v3.c`: Maqueen Plus V3 コプロセッサ（I2C `0x10`）用ドライバ（モーター、RGB LED、サーボ、5ch ラインセンサー、光センサー）
  - `matrix_tof.c`: 8×8 マトリクス ToF センサー SEN0628（I2C `0x33`）用ドライバ
- `target/`（プラットフォーム依存の HAL 実装）
  - `sim/hal_sim.c`: PC シミュレータ。半径 `0.40m` の円形黒線コースと円柱障害物を仮想再現し、I2C 通信・差動二輪運動・レイキャスト測距をエミュレート。10 秒間の走行ログ（位置・角度・PWM・センサー値）を CSV 形式で標準出力に出力します。
  - `nrf52833/hal_nrf52833.c`, `nrf52833/startup.c`, `nrf52833/nrf52833.ld`: micro:bit V2（nRF52833）向けベアメタル実装。OS や外部 SDK を使わずレジスタを直接制御し、書き込み用 `.hex` ファイルを生成します。

## ビルド・実行

- **PC シミュレータ**
  ```sh
  make sim && ./build/sim/maqueen_v3_sim
  ```
- **micro:bit V2 実機ファームウェア**（要 `arm-none-eabi-gcc`、出力: `build/fw/maqueen_v3.hex`）
  ```sh
  make fw
  ```
- **クリーン**
  ```sh
  make clean
  ```

## AI 組み込みガードレール（3層分離 & HAL の AI 変更禁止）

生成 AI による組み込みコード変更に対して、**HAL レイヤ以外からのレジスタ直接アクセス禁止**と **AI による HAL 変更禁止**をツール実行前・ビルド時・コミット時に強制します（詳細は [adr/0001-hal-guardrails-and-auth.md](adr/0001-hal-guardrails-and-auth.md)）。

- **3層分離静的解析（`scripts/guardrail_check.py`）**
  - **Layer 1（HAL）**: `include/hal.h`, `include/hal_*.h`, `target/**` — MMIO / `volatile` / インラインアセンブリ許可。`PreToolUse` により AI からの編集・シェル変更を常に禁止（人間は通常通り編集・コミット可能）。
  - **Layer 2（Driver）**: `src/maqueen_v3.c`, `src/matrix_tof.c`, `src/drivers/**`, `src/drv_*.c` — `hal.h` API 経由のみ許可。MMIO・整数↔ポインタ変換・`volatile`・`asm`・ポインタ `union`・ローカル `extern`・ハードウェア系 `#pragma`/`__attribute__`・プラットフォーム `#ifdef`・OS/ベンダヘッダは禁止（`<string.h>`, `<math.h>`, `__attribute__((unused))` 等の一般的な C 記述は許可）。
  - **Layer 3（App）**: その他の `src/**`, `include/**` — Layer 2 の制限に加え、`hal_i2c_*` / `hal_gpio_*` / `hal_init` 等の低レベル HAL 参照を禁止（時間 API `hal_delay_*`, `hal_millis`, `hal_micros` とドライバ API のみ許可）。
- **ガードレール検証・テスト・フック導入**
  ```sh
  make install-hooks                 # 初回: pre-commit フレームワークでフックをインストール
  make check                         # 3層静的解析 (Lex + Clang AST + nm)
  python3 scripts/test_guardrails.py # 静的解析・PreToolUse の自動テスト
  ```

> **注意**: 実機へ書き込む前に、`include/matrix_tof.h` の `TOF_CMD_*` コマンド ID や V3 の各種レジスタ定義を DFRobot の公式ライブラリ（`DFRobot_MatrixLidar` / `pxt-DFRobot_MaqueenPlus_v20`）と照合してください。
