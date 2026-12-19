# えがき窓（EgakiMado）

Ubuntu で画像生成AIを日本語で使うためのソフトです。
[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) の `sd-cli` を、ボタン操作で使えるようにします。
グラフィックボードがない、内蔵GPUだけのパソコンでも動きます（Vulkan を使用）。

「〜窓」シリーズの1つで、Windows から Ubuntu に来た人にも使いやすいように作っています。

## できること

- **はじめての準備ガイド**：初めて起動すると、部品のインストール・sd-cli の作成・おすすめモデルのダウンロード・テスト生成を、ボタンで順番に進められます

- **日本語で指示**：「夕焼けの海辺を歩く白い犬」のように日本語で書くと、LM Studio のローカルAIが英語のプロンプトに変換します
- **英語を読まずに少しだけ直す**：「直したいこと」欄に「空を夕焼けに」「人を消す」のように日本語で書くと、その部分だけ英語を書き換えます（「↶ 戻す」で元に戻せます）
- **部品（札）で見る**：英語のプロンプトを「富士山」「夕焼け空」のような日本語の札にして並べます。札をクリックして、書き直す・消す・強める／弱める・並べ替えができます
- **モデルを一覧から選ぶ**：モデルフォルダに置いたモデルが自動で並びます。ステップ数・CFG・サイズはモデルごとに覚えておきます
- **種類の切り替え**：汎用・アニメ（タグ形式に変換）・写真（写真向けの言葉を自動で追加）
- **画風ボタン**：水彩・アニメ・写真風・油絵・鉛筆画・ピクセル・絵本・浮世絵
- **いろいろなサイズ**：正方形・横長16:9（1344×768、1280×720、1024×576、912×512）・縦長9:16 など。一覧にない大きさも「1600x896」のように入力できます
- **画家風ボタン**：ボス・ブリューゲル・ルソー・マグリット・北斎・若冲・モネ・ゴッホ・フェルメール・ミュシャ
- **言葉を足すボタン**：時間帯・天気・撮り方・光・雰囲気の言葉を、日本語で選んで追加
- **テンプレート**：よく使うプロンプトに名前を付けて保存
- **進捗バーと残り時間**：終わったらデスクトップ通知と音でお知らせ
- **寝ている間にたくさん作る**：最大999枚、または「止めるまで続ける」。失敗しても1回やり直し、だめなら飛ばして次へ進みます。保存先の空きが少なくなったら自動で止まります
- **おまかせバリエーション**：1枚ごとに時間帯・天気などの言葉や画風をランダムに変えます
- **終わったらスリープ／シャットダウン**：1分前に知らせて、「やめる」で取り消せます
- **予約リスト**：「富士山を写真モデルで20枚 → 猫をアニメモデルで20枚」のように、内容の違う注文を並べて順番に作ります
- **朝の見返し**：日付ごとのフォルダに保存。「🌅 見返す」で1枚ずつ大きく表示（←→で移動、Fで★、スペースでスライドショー）。★を付けた画像だけをまとめてコピーできます
- **履歴の検索・絞り込み**：プロンプトで検索、モデルや日付で絞り込み
- **2倍にする**：気に入った1枚を2倍の大きさに。拡大専用のAI（Real-ESRGAN）が使えればそれで、使えなければAIで描き込みながら拡大します
- **壁紙にする**：ボタン1つでデスクトップの壁紙に
- **窓シリーズへ送る**：[かざり窓](https://github.com/kenjiiida-commits/KazariMado)でサムネイルの背景に、[つむぎ窓](https://github.com/kenjiiida-commits/TsumugiMado)でスライドショー動画に
- **履歴**：お気に入り（★）、ゴミ箱への削除、2枚を並べて比較
- **条件の記録**：作った画像の条件（プロンプト・シードなど）を保存し、あとで入力欄に戻せます
- **画像から画像を作る**（img2img）：手持ちの写真や作った画像を元に描き直します
- **LoRA**：画風を足す追加ファイルを選んで使えます

## 必要なもの

| もの | 説明 |
|---|---|
| Ubuntu 25.04 以降 | Ubuntu 26.04 で動作確認しています |
| stable-diffusion.cpp の `sd-cli` | 自分でビルドします（下の手順） |
| 画像生成モデル | SDXL 系の `.safetensors` ファイル（下のおすすめ） |
| LM Studio（なくても可） | 日本語→英語の変換に使います |

`sd-cli` とモデルファイルは、このソフトには含まれていません。

## 準備

えがき窓を初めて起動すると「はじめての準備」画面が開き、下の 1〜3 をボタンで進められます（あとから「設定」タブでも開けます）。
手で準備したい人は、次の手順でもできます。

### 1. sd-cli を作る（Vulkan 版）

```bash
sudo apt install build-essential libvulkan-dev glslc spirv-headers git cmake
cd ~
git clone --recursive https://github.com/leejet/stable-diffusion.cpp
cd stable-diffusion.cpp
mkdir build && cd build
cmake .. -DSD_VULKAN=ON
cmake --build . --config Release
```

`~/stable-diffusion.cpp/build/bin/sd-cli` ができれば成功です。この場所なら、えがき窓が自動で見つけます。

### 2. モデルを置く

モデルは `~/sd-models` フォルダに置きます。最初の1つには、軽くて速い SDXL-Turbo がおすすめです。

| 用途 | モデル | 入手先 |
|---|---|---|
| 速い・お試し | SDXL-Turbo | https://huggingface.co/stabilityai/sdxl-turbo |
| 速くてきれい | DreamShaper XL Lightning | https://huggingface.co/Lykon/dreamshaper-xl-lightning |
| アニメ | Animagine XL 4.0 | https://huggingface.co/CagliostroLab/Animagine-XL-4.0 |
| 写真 | RealVisXL V5.0 | https://huggingface.co/SG161222/RealVisXL_V5.0 |
| 写真・速い | Juggernaut XL Lightning | https://huggingface.co/RunDiffusion/Juggernaut-XL-Lightning |

```bash
mkdir -p ~/sd-models/lora
mv ~/ダウンロード/*.safetensors ~/sd-models/
```

LoRA は `~/sd-models/lora` に置きます。

「2倍にする」で拡大専用のAIを使うときは、[Real-ESRGAN x4](https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth)（約64MB、BSD-3-Clause）を `~/sd-models/upscale/RealESRGAN_x4plus.pth` に置きます（はじめての準備でもダウンロードできます）。sd-cli がこの機能に対応しているかは、「設定」タブの「sd-cli が対応しているか調べる」で確かめられます。

### 3. LM Studio（日本語で指示したいとき）

1. [LM Studio](https://lmstudio.ai/) を入れて、小さめのLLM（例：`qwen/qwen3-4b-2507`）をダウンロードします
2. 「Developer」画面でサーバーを起動します（ターミナルなら `lms server start`）

考える過程を出す「Thinking」タイプより、すぐ答える「Instruct」タイプのほうが安定します。

## インストール

[Releases](https://github.com/kenjiiida-commits/EgakiMado/releases) から `egakimado_*_all.deb` をダウンロードして、次を実行します。

```bash
cd ~/ダウンロード
sudo apt install ./egakimado_*_all.deb
```

アプリ一覧の「えがき窓」から起動します。ターミナルなら `egakimado` で起動できます。

### ソースから動かす

```bash
sudo apt install python3-pyside6.qtwidgets python3-pyside6.qtnetwork
python3 egakimado.py
```

### DEB を自分で作る

```bash
bash packaging/build_deb.sh
```

## 使い方

1. 「モデル」で使うモデルを選びます（新しく置いたら ↻ を押します）
2. 「日本語で指示」に描きたいものを書いて「🔁▶ 変換して生成」を押します
   （英語が書けるなら「プロンプト」に直接書いて「▶ 生成する」でもOK）
3. できた画像は `~/Pictures/sd-output/日付/` に保存され、右側の履歴に並びます

### 寝ている間にたくさん作る

1. 「生成」タブで設定を決めて「＋ 予約に追加」を押します（何件でも）
2. 「寝る前に」で「終わったら：スリープ」を選びます
3. 「予約」タブの「▶ 予約を順番に実行」を押します
4. 朝、右上の「🌅 見返す」で、ゆうべの作品を見ながら★を付けます

### 時間の目安（内蔵GPU Radeon 760M の場合）

| モデル | 1枚あたり |
|---|---|
| SDXL-Turbo（512×512・4ステップ） | 約10秒 |
| RealVisXL（1024×1024・30ステップ） | 数分 |

## 注意

- 生成した画像の扱いは、使ったモデルのライセンスに従ってください
- 実在の人物になりすます画像や、他人の権利を傷つける画像は作らないでください
- パソコンのメモリが少ないときは、LM Studio のLLMと画像生成が同時に動くと重くなります。設定タブの「変換が終わったらLLMを外す」を使ってください

## ライセンス

MIT License（[LICENSE](LICENSE)）

作者：飯田顕治（Kenji Iida）

画像生成の本体には [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)（MIT License）を使っています。
