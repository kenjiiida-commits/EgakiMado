#!/usr/bin/env python3
"""
えがき窓（EgakiMado）— stable-diffusion.cpp の sd-cli を使う画像生成GUI
Copyright (c) 2026 飯田顕治 (Kenji Iida)  MIT License
- 日本語の指示を LM Studio のLLMで英語プロンプトに変換
- 画風ボタン
- 生成条件を画像と同じ名前の .json に記録し、あとで入力欄に戻せる
- モデルフォルダのモデルを一覧から選び、モデルごとに設定を覚える
- 進捗バー・残り時間・完了通知、履歴のお気に入り/削除/比較、プロンプト補助
必要: PySide6
"""
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
from datetime import timedelta
from datetime import datetime

from PySide6.QtCore import QByteArray, QFile, QPoint, QProcess, QRect, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QImage, QImageReader, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGroupBox, QInputDialog, QLayout, QMenu, QScrollArea, QToolButton,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter,
    QTabWidget, QVBoxLayout, QWidget,
)

APP_NAME = "えがき窓"
APP_VERSION = "1.8.0"
HOME = os.path.expanduser("~")
DEFAULT_SD_CLI = os.path.join(HOME, "stable-diffusion.cpp/build/bin/sd-cli")
DEFAULT_MODELS_DIR = os.path.join(HOME, "sd-models")
MODEL_EXT = (".safetensors", ".gguf", ".ckpt")
DEFAULT_OUT = os.path.join(HOME, "Pictures/sd-output")
DEFAULT_LMS_URL = "http://localhost:1234"
DEFAULT_LORA_DIR = os.path.join(HOME, "sd-models/lora")
DEFAULT_LMS_CLI = os.path.join(HOME, ".lmstudio/bin/lms")

# サイズの一覧（幅x高さ）。SDXL は 1024×1024 前後の大きさがいちばんきれいに描ける
SIZES = [
    # 正方形
    "512x512", "768x768", "1024x1024",
    # 横長 16:9（YouTube・動画・サムネ向け）
    "912x512", "1024x576", "1280x720", "1344x768",
    # 横長（そのほか）
    "768x512", "1152x896", "1216x832", "1536x640",
    # 縦長
    "512x768", "576x1024", "768x1344", "832x1216", "896x1152",
]


def size_label(w, h):
    """サイズの横に出す説明（向き・比率・大きさ）"""
    common = [((16, 9), "16:9"), ((9, 16), "9:16"), ((4, 3), "4:3"), ((3, 4), "3:4"),
              ((3, 2), "3:2"), ((2, 3), "2:3"), ((1, 1), "1:1"), ((21, 9), "21:9"), ((9, 21), "9:21")]
    r = w / h
    ratio = None
    for (a, b), name in common:
        t = a / b
        if abs(r - t) < 0.002:
            ratio = name
            break
        if abs(r - t) / t < 0.035:
            ratio = f"ほぼ{name}"
            break
    if ratio is None:
        ratio = f"{r:.2f}:1"
    kind = "正方形" if w == h else ("横長" if w > h else "縦長")
    mp = w * h / 1_000_000
    tip = ""
    if mp > 1.3:
        tip = "　大きめ：時間がかかります"
    elif mp < 0.5:
        tip = "　小さめ：SDXL-Turbo 向き"
    return f"{kind} {ratio}・約{mp:.1f}メガピクセル{tip}"


def normalize_size(text):
    """「1280×720」「1280 x 720」などを「1280x720」にし、8の倍数・256〜2048 にそろえる"""
    m = re.match(r"\s*(\d{2,5})\s*[x×X＊*]\s*(\d{2,5})\s*$", text or "")
    if not m:
        return None
    w, h = (min(max(int(v), 256), 2048) for v in m.groups())
    w, h = (w + 4) // 8 * 8, (h + 4) // 8 * 8
    return f"{w}x{h}"

ANIME_QUALITY = "masterpiece, high score, great score, absurdres"
ANIME_NEGATIVE = (
    "lowres, bad anatomy, bad hands, text, error, missing fingers, extra digits, "
    "fewer digits, cropped, worst quality, low quality, low score, bad score, "
    "average score, signature, watermark, username, blurry"
)

PHOTO_QUALITY = "photorealistic, sharp focus, high detail, natural lighting"
PHOTO_NEGATIVE = (
    "bad hands, bad anatomy, ugly, deformed, face asymmetry, eyes asymmetry, "
    "deformed eyes, deformed mouth, cartoon, painting, illustration, blurry, text, watermark"
)

# モデルの「種類」：プロンプトの変換方法と、自動で足す言葉が変わる
KINDS = {
    "general": {"label": "⚡ 汎用", "tags": False, "quality": "", "negative": ""},
    "anime": {"label": "🎨 アニメ", "tags": True, "quality": ANIME_QUALITY, "negative": ANIME_NEGATIVE},
    "photo": {"label": "📷 写真", "tags": False, "quality": PHOTO_QUALITY, "negative": PHOTO_NEGATIVE},
}
OLD_PRESET_TO_KIND = {"turbo": "general", "anime": "anime", "photo": "photo"}


def guess_model_defaults(path):
    """ファイル名から、そのモデルに合いそうな最初の設定を決める"""
    n = os.path.basename(path).lower()
    is_photo = any(k in n for k in ("realvis", "juggernaut", "photo", "realistic"))
    if "turbo" in n:
        return {"steps": 4, "cfg": 1.0, "size": "512x512", "kind": "photo" if is_photo else "general"}
    if "lightning" in n or "hyper" in n or "lcm" in n:
        return {"steps": 6, "cfg": 2.0, "size": "1024x1024", "kind": "photo" if is_photo else "general"}
    if any(k in n for k in ("animagine", "illustrious", "noob", "pony", "anime")):
        return {"steps": 25, "cfg": 5.0, "size": "832x1216", "kind": "anime"}
    if "juggernaut" in n:
        return {"steps": 30, "cfg": 4.5, "size": "832x1216", "kind": "photo"}
    if is_photo:
        return {"steps": 30, "cfg": 5.0, "size": "1024x1024", "kind": "photo"}
    return {"steps": 25, "cfg": 5.0, "size": "1024x1024", "kind": "general"}


STEP_RE = re.compile(r"(\d+)/(\d+)\s*-\s*([\d.]+)\s*(s/it|it/s)")
RETRY_WAIT_SEC = 15          # 失敗したとき、やり直すまで待つ秒数
MAX_CONSEC_FAIL = 3          # 何枚続けて失敗したら止めるか
MIN_FREE_GB = 1.5            # 保存先の空きがこれより少なくなったら止める
HANG_LIMIT_SEC = 20 * 60     # sd-cli が何も出力しないまま、この秒数たったら止まったとみなす
SOUND_FILES = (
    "/usr/share/sounds/freedesktop/stereo/complete.oga",
    "/usr/share/sounds/freedesktop/stereo/bell.oga",
    "/usr/share/sounds/Yaru/stereo/complete.oga",
)


def scan_images(root):
    """保存先と、その1つ下のフォルダ（日付フォルダ）にある png を、新しい順に返す"""
    found = []
    if not os.path.isdir(root):
        return found
    root = os.path.normpath(root)
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if os.path.normpath(dirpath) != root:
            dirs[:] = []  # 2段目より深くは見ない
        for f in files:
            if f.lower().endswith(".png") and not f.startswith("."):
                pth = os.path.join(dirpath, f)
                try:
                    found.append((os.path.getmtime(pth), pth))
                except OSError:
                    pass
    found.sort(reverse=True)
    return [pth for _, pth in found]


def make_thumb(path, size=140):
    """大きな画像でも速くサムネイルを作る（読み込むときに縮小する）"""
    r = QImageReader(path)
    r.setAutoTransform(True)
    sz = r.size()
    if sz.isValid():
        r.setScaledSize(sz.scaled(size, size, Qt.KeepAspectRatio))
    img = r.read()
    return QPixmap.fromImage(img) if not img.isNull() else QPixmap()


def image_day(path, meta):
    """画像を作った日（YYYY-MM-DD）"""
    if meta and meta.get("created"):
        return meta["created"][:10]
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
    except OSError:
        return ""


DATE_FILTERS = [("すべての日", None), ("今日", 0), ("昨日から", 1), ("この7日間", 6), ("この30日間", 29)]


def fmt_time(sec):
    sec = max(0, int(sec + 0.5))
    if sec >= 3600:
        return f"{sec // 3600}時間{sec % 3600 // 60}分"
    if sec >= 60:
        return f"{sec // 60}分{sec % 60:02d}秒"
    return f"{sec}秒"


def old_map_keys():
    return ("turbo", "anime", "photo")

# 画風ボタン： (表示名, プロンプトに足す英語)
# 名画家風ボタン：(表示名, プロンプトの先頭に足す英語)
PAINTERS = [
    ("ボス", "in the style of Hieronymus Bosch, surreal medieval panel painting, swarms of strange tiny creatures, intricate detail"),
    ("ブリューゲル", "in the style of Pieter Bruegel the Elder, flemish renaissance painting, panoramic view, crowds of tiny villagers, earthy colors"),
    ("ルソー", "in the style of Henri Rousseau, naive art, lush dense jungle, flat stylized leaves, dreamlike"),
    ("マグリット", "in the style of Rene Magritte, surrealism, smooth flat oil painting, clear blue sky with white clouds, crisp edges"),
    ("北斎", "in the style of Katsushika Hokusai, ukiyo-e woodblock print, bold outlines, prussian blue"),
    ("若冲", "in the style of Ito Jakuchu, edo period japanese painting, extremely detailed birds and flowers, vivid colors"),
    ("モネ", "in the style of Claude Monet, impressionism, soft broken brushstrokes, shimmering light"),
    ("ゴッホ", "in the style of Vincent van Gogh, thick swirling impasto brushstrokes, vivid yellow and blue"),
    ("フェルメール", "in the style of Johannes Vermeer, dutch golden age painting, soft window light, calm interior"),
    ("ミュシャ", "in the style of Alphonse Mucha, art nouveau, decorative floral frame, flowing lines, pastel colors"),
]

STYLES = [
    ("水彩", "watercolor painting, soft colors, paper texture"),
    ("アニメ", "anime style, cel shading, vibrant colors, clean lineart"),
    ("写真風", "photorealistic, natural lighting, high detail, 35mm photo"),
    ("油絵", "oil painting, thick brush strokes, canvas texture"),
    ("鉛筆画", "pencil sketch, graphite, monochrome, hand drawn"),
    ("ピクセル", "pixel art, 16-bit, retro game style"),
    ("絵本", "children's picture book illustration, gentle, warm colors"),
    ("浮世絵", "ukiyo-e, japanese woodblock print"),
]

# プロンプト補助ボタン：(ボタン名, [(日本語, 英語), ...])
PROMPT_HELPERS = [
    ("🕒 時間帯", [("朝焼け", "sunrise"), ("昼の光", "midday sun"), ("夕焼け", "golden hour"),
                 ("日没後の青", "blue hour"), ("夜", "night"), ("星空", "starry night sky")]),
    ("☁ 天気", [("快晴", "clear blue sky"), ("曇り", "overcast"), ("霧", "misty, fog"),
               ("雨", "rain"), ("雨上がり", "after rain, wet ground, reflections"), ("雪", "snowfall"),
               ("迫力のある雲", "dramatic clouds")]),
    ("📷 撮り方", [("広角", "wide angle"), ("望遠", "telephoto lens"), ("空撮", "aerial view"),
                 ("接写", "macro shot"), ("背景ぼかし", "shallow depth of field, bokeh"),
                 ("長時間露光", "long exposure"), ("フィルム写真", "35mm film photo, film grain"),
                 ("見上げる", "low angle shot"), ("見下ろす", "high angle shot")]),
    ("💡 光", [("柔らかい光", "soft light"), ("逆光", "backlight, rim light"), ("ドラマチック", "dramatic lighting"),
              ("木漏れ日", "sunbeams through trees"), ("ネオン", "neon lights"), ("ろうそく", "candlelight"),
              ("スタジオ照明", "studio lighting")]),
    ("🎭 雰囲気", [("静か", "serene, calm"), ("幻想的", "dreamlike, ethereal"), ("映画風", "cinematic"),
                 ("懐かしい", "nostalgic"), ("明るく楽しい", "bright and cheerful"), ("重厚・暗め", "moody, dark"),
                 ("ミニチュア風", "tilt-shift, miniature")]),
]

TRANSLATE_SYSTEM = (
    "You convert a Japanese description of a picture into an English prompt for "
    "Stable Diffusion.\n"
    "Rules:\n"
    "- Output ONLY the prompt, on one line. No explanations, no quotes, no Japanese.\n"
    "- 6 to 12 short phrases separated by commas, 40 words at most in total.\n"
    "- Main subject first, then setting, lighting, mood, composition.\n"
    "- Never repeat the same idea. Never add things that contradict each other.\n"
    "- Only describe what the user asked for; do not invent extra themes.\n"
    "- If the user names an artist or art movement, ALWAYS keep it near the start "
    "(e.g. 'in the style of Rene Magritte, surrealism') and add 3-4 phrases that "
    "describe that artist's typical motifs and painting technique.\n"
    "Example input: 夕焼けの海辺を歩く白い犬\n"
    "Example output: a white dog walking on a beach, sunset, orange sky, gentle waves, "
    "warm light, wide shot"
)
TAG_SYSTEM = (
    "You convert a Japanese description of a character picture into Danbooru-style "
    "tags for an anime image model (Animagine XL).\n"
    "Rules:\n"
    "- Output ONLY the tags on one line, separated by commas. No explanations, no Japanese.\n"
    "- Start with the count tag (1girl, 1boy, 2girls, solo ...), then hair, eyes, "
    "clothes, expression, pose, background, lighting.\n"
    "- Use common booru tags in lowercase (e.g. long hair, twintails, blue eyes, "
    "school uniform, smile, looking at viewer, upper body, outdoors, cherry blossoms).\n"
    "- 10 to 20 tags. Never repeat a tag. Do not add quality tags.\n"
    "- Only describe what the user asked for.\n"
    "- If the user names an artist or art style, keep it as a tag (e.g. 'art nouveau', 'by alphonse mucha').\n"
    "Example input: 銀髪で青い目の女の子、制服、桜の下で笑っている\n"
    "Example output: 1girl, solo, silver hair, long hair, blue eyes, school uniform, "
    "smile, looking at viewer, cherry blossoms, outdoors, upper body"
)
LIMITS = {False: (14, 50), True: (22, 60)}

EDIT_SYSTEM = (
    "You edit an existing Stable Diffusion prompt (English, comma-separated phrases).\n"
    "The user gives the current prompt and a requested change written in Japanese.\n"
    "Rules:\n"
    "- Apply ONLY the requested change. Keep every other phrase exactly as it is, in the same order.\n"
    "- To replace something, change only the phrases about it. To remove something, delete those phrases.\n"
    "- To add something, add short English phrases near related phrases.\n"
    "- Keep weights like (word:1.3) and artist names unchanged unless asked.\n"
    "- Output ONLY the full edited prompt on one line. No explanations, no quotes, no Japanese."
)
PHRASE_SYSTEM = (
    "Translate the Japanese text into one short English phrase for a Stable Diffusion prompt "
    "(2 to 8 words). Output ONLY the phrase. No quotes, no explanations."
)
PHRASE_TAG_SYSTEM = (
    "Translate the Japanese text into one or two Danbooru-style tags in lowercase for an anime "
    "image model. Output ONLY the tags, separated by commas. No explanations."
)
TO_JA_SYSTEM = (
    "Translate each English line into short, natural Japanese (a few words). "
    "Output exactly one line per input line, in the same order. "
    "No numbering, no English, no extra text."
)  # (最大フレーズ数, 最大単語数)


def tidy_prompt(text, tags=False):
    """カンマ区切りのフレーズを重複なく、長すぎないように整える"""
    max_phrases, max_words = LIMITS[tags]
    seen, out, words = set(), [], 0
    for ph in text.replace("\n", ",").split(","):
        ph = " ".join(ph.split()).strip(" .")
        key = ph.lower()
        if not ph or key in seen:
            continue
        n = len(ph.split())
        if len(out) >= max_phrases or words + n > max_words:
            break
        seen.add(key)
        out.append(ph)
        words += n
    return ", ".join(out)


class ImeTextEdit(QPlainTextEdit):
    """日本語入力（Mozcなど）で変換中は、薄い例文（プレースホルダー）を隠す"""

    def __init__(self, *a):
        super().__init__(*a)
        self._placeholder = ""

    def setPlaceholderText(self, text):
        self._placeholder = text
        super().setPlaceholderText(text)

    def inputMethodEvent(self, e):
        composing = bool(e.preeditString())
        super().setPlaceholderText("" if composing else self._placeholder)
        super().inputMethodEvent(e)


class PathRow(QWidget):
    """パス入力欄＋「選ぶ」ボタン"""

    def __init__(self, text, pick_dir=False):
        super().__init__()
        self.pick_dir = pick_dir
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(text)
        btn = QPushButton("選ぶ…")
        btn.clicked.connect(self.pick)
        lay.addWidget(self.edit)
        lay.addWidget(btn)

    def pick(self):
        start = os.path.dirname(self.text()) or HOME
        if self.pick_dir:
            p = QFileDialog.getExistingDirectory(self, "フォルダを選ぶ", self.text() or HOME)
        else:
            p, _ = QFileDialog.getOpenFileName(self, "ファイルを選ぶ", start)
        if p:
            self.edit.setText(p)

    def text(self):
        return os.path.expanduser(self.edit.text().strip())


class InitImageBox(QWidget):
    """元にする画像：サムネイル＋選ぶ/外すボタン。画像をドラッグ＆ドロップでも指定できる"""

    IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")

    def __init__(self, on_change):
        super().__init__()
        self.on_change = on_change
        self.path = ""
        self.setAcceptDrops(True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.thumb = QLabel("なし\n（ここに画像を\nドロップ）")
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setFixedSize(96, 96)
        self.thumb.setStyleSheet("border:1px dashed #888; border-radius:4px; color:#888; font-size:11px;")
        col = QVBoxLayout()
        pick = QPushButton("画像を選ぶ…")
        pick.clicked.connect(self.pick)
        self.clear_btn = QPushButton("外す")
        self.clear_btn.clicked.connect(lambda: self.set_path(""))
        self.name = QLabel("")
        self.name.setWordWrap(True)
        self.name.setStyleSheet("color:#888; font-size:11px;")
        col.addWidget(pick)
        col.addWidget(self.clear_btn)
        col.addWidget(self.name)
        col.addStretch(1)
        lay.addWidget(self.thumb)
        lay.addLayout(col, 1)
        self.set_path("")

    def pick(self):
        start = os.path.dirname(self.path) if self.path else os.path.join(HOME, "Pictures")
        p, _ = QFileDialog.getOpenFileName(self, "元にする画像を選ぶ", start, "画像 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if p:
            self.set_path(p)

    def set_path(self, p):
        if p and QPixmap(p).isNull():
            QMessageBox.warning(self, "確認", f"画像として読み込めませんでした:\n{p}")
            return
        self.path = p
        self.clear_btn.setEnabled(bool(p))
        if p:
            pix = QPixmap(p)
            self.thumb.setPixmap(pix.scaled(96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.name.setText(f"{os.path.basename(p)}\n{pix.width()}×{pix.height()}")
        else:
            self.thumb.setPixmap(QPixmap())
            self.thumb.setText("なし\n（ここに画像を\nドロップ）")
            self.name.setText("")
        self.on_change(p)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            f = url.toLocalFile()
            if f.lower().endswith(self.IMG_EXT):
                self.set_path(f)
                return


def prepare_init_image(src, w, h, dst):
    """元画像を生成サイズ (w×h) に合わせて、はみ出す分を中央で切り取って保存する"""
    img = QImage(src)
    if img.isNull():
        return False
    scaled = img.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = (scaled.width() - w) // 2
    y = (scaled.height() - h) // 2
    return scaled.copy(x, y, w, h).convertToFormat(QImage.Format_RGB888).save(dst, "PNG")


class CompareDialog(QDialog):
    """2枚の画像を並べて比べる"""

    def __init__(self, parent, paths, infos):
        super().__init__(parent)
        self.setWindowTitle("2枚を比べる")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1300, 800)
        self.paths = paths
        lay = QHBoxLayout(self)
        self.labels = []
        for path, info in zip(paths, infos):
            col = QVBoxLayout()
            img = QLabel()
            img.setAlignment(Qt.AlignCenter)
            img.setMinimumSize(300, 300)
            img.setStyleSheet("background:#222; border-radius:6px;")
            txt = QLabel(info)
            txt.setWordWrap(True)
            txt.setTextInteractionFlags(Qt.TextSelectableByMouse)
            txt.setMaximumHeight(110)
            col.addWidget(img, 1)
            col.addWidget(txt)
            lay.addLayout(col, 1)
            self.labels.append(img)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._fit)

    def _fit(self):
        for path, lab in zip(self.paths, self.labels):
            pix = QPixmap(path)
            if not pix.isNull():
                lab.setPixmap(pix.scaled(lab.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))


# ================= はじめての準備 =================
BUILD_PKGS = ["build-essential", "libvulkan-dev", "glslc", "spirv-headers", "git", "cmake",
              "mesa-vulkan-drivers"]
SDCPP_DIR = os.path.join(HOME, "stable-diffusion.cpp")
SDCPP_URL = "https://github.com/leejet/stable-diffusion.cpp"
BUILD_SCRIPT = r"""set -e
cd "$HOME"
if [ -d stable-diffusion.cpp/.git ]; then
  echo ">>> 最新版に更新します"
  cd stable-diffusion.cpp
  git pull
  git submodule update --init --recursive
else
  echo ">>> ダウンロードします"
  git clone --recursive %s
  cd stable-diffusion.cpp
fi
mkdir -p build
cd build
echo ">>> 準備（cmake）"
cmake .. -DSD_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
echo ">>> 組み立て（ビルド）。10分ほどかかります"
cmake --build . --config Release -j "$(nproc)"
echo ">>> できました: $PWD/bin/sd-cli"
""" % SDCPP_URL

HF = "https://huggingface.co/"
RECOMMENDED_MODELS = [
    ("⚡ 速い・お試し（最初の1つにおすすめ）", "SDXL-Turbo", "sd_xl_turbo_1.0_fp16.safetensors",
     HF + "stabilityai/sdxl-turbo/resolve/main/sd_xl_turbo_1.0_fp16.safetensors", 6.94),
    ("⚡ 速くてきれい・万能", "DreamShaper XL Lightning", "DreamShaperXL_Lightning-SFW.safetensors",
     HF + "Lykon/dreamshaper-xl-lightning/resolve/main/DreamShaperXL_Lightning-SFW.safetensors", 6.94),
    ("🎨 アニメ", "Animagine XL 4.0", "animagine-xl-4.0-opt.safetensors",
     HF + "cagliostrolab/animagine-xl-4.0/resolve/main/animagine-xl-4.0-opt.safetensors", 6.94),
    ("📷 写真（時間はかかるがきれい）", "RealVisXL V5.0", "RealVisXL_V5.0_fp16.safetensors",
     HF + "SG161222/RealVisXL_V5.0/resolve/main/RealVisXL_V5.0_fp16.safetensors", 6.94),
    ("🔍 2倍にする機能用（拡大専用のAI）", "Real-ESRGAN x4", "upscale/RealESRGAN_x4plus.pth",
     "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth", 0.07),
]
UPSCALE_MODEL_REL = os.path.join("upscale", "RealESRGAN_x4plus.pth")
UPSCALE_STRENGTH = 0.35   # AI描き込みで2倍にするときの「変化の強さ」


_CAPS_CACHE = {}


def sd_cli_caps(cli):
    """sd-cli の説明（-h）を読んで、使える機能を調べる"""
    try:
        key = (cli, os.path.getmtime(cli))
    except OSError:
        return {"upscale_model": False, "upscale_mode": False, "vae_tiling": False, "help": ""}
    if key in _CAPS_CACHE:
        return _CAPS_CACHE[key]
    out = ""
    try:
        r = subprocess.run([cli, "-h"], capture_output=True, text=True, timeout=20)
        out = (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError):
        pass
    # 「-M, --mode」の選択肢に upscale があるときだけ、できあがった画像を拡大できる
    mode_txt = ""
    m = re.search(r"(?:^|\s)(?:-M\b|--mode\b)", out)
    if m:
        mode_txt = re.sub(r"--upscale-[a-z-]+", "", out[m.start():m.start() + 300])
    caps = {
        "upscale_model": "--upscale-model" in out,
        "upscale_mode": bool(re.search(r"\bupscale\b", mode_txt)),
        "vae_tiling": "--vae-tiling" in out,
        "help": out,
    }
    _CAPS_CACHE[key] = caps
    return caps


def missing_packages(pkgs):
    missing = []
    for pkg in pkgs:
        try:
            r = subprocess.run(["dpkg-query", "-W", "-f=${Status}", pkg],
                               capture_output=True, text=True, timeout=10)
            if "install ok installed" not in r.stdout:
                missing.append(pkg)
        except (OSError, subprocess.SubprocessError):
            missing.append(pkg)
    return missing


class SetupDialog(QDialog):
    """はじめての準備：パッケージ → sd-cli のビルド → モデルのダウンロード → テスト"""

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle(f"{APP_NAME} — はじめての準備")
        self.resize(820, 860)
        self.proc = None
        self.reply = None
        self.dl_queue = []
        self.dl_file = None

        lay = QVBoxLayout(self)
        intro = QLabel("画像を作るには、①部品 ②画像生成の本体（sd-cli）③モデル の3つが必要です。"
                       "上から順番にボタンを押してください。✅ になっていれば済んでいます。")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        # ① パッケージ
        g1 = QGroupBox("① 必要な部品（パッケージ）")
        l1 = QHBoxLayout(g1)
        self.s1 = QLabel("")
        self.s1.setWordWrap(True)
        self.b1 = QPushButton("入れる（パスワードを聞かれます）")
        self.b1.clicked.connect(self.install_packages)
        l1.addWidget(self.s1, 1)
        l1.addWidget(self.b1)
        lay.addWidget(g1)

        # ② sd-cli
        g2 = QGroupBox("② 画像生成の本体（stable-diffusion.cpp の sd-cli）")
        l2 = QHBoxLayout(g2)
        self.s2 = QLabel("")
        self.s2.setWordWrap(True)
        self.b2 = QPushButton("作る（10分ほど）")
        self.b2.clicked.connect(self.build_sdcli)
        l2.addWidget(self.s2, 1)
        l2.addWidget(self.b2)
        lay.addWidget(g2)

        # ③ モデル
        g3 = QGroupBox("③ モデル（絵の描き方を覚えたファイル。1つ約7GB）")
        l3 = QVBoxLayout(g3)
        self.model_checks = []
        for label, name, fname, url, gb in RECOMMENDED_MODELS:
            cb = QCheckBox()
            cb.setProperty("fname", fname)
            cb.setProperty("url", url)
            cb.setProperty("gb", gb)
            cb.setProperty("label", f"{label}：{name}（{gb:.1f}GB）")
            l3.addWidget(cb)
            self.model_checks.append(cb)
        r3 = QHBoxLayout()
        self.s3 = QLabel("")
        self.s3.setWordWrap(True)
        self.b3 = QPushButton("チェックしたものをダウンロード")
        self.b3.clicked.connect(self.download_models)
        open_web = QPushButton("ブラウザで探す")
        open_web.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(HF + "models?other=base_model:stabilityai/stable-diffusion-xl-base-1.0")))
        r3.addWidget(self.s3, 1)
        r3.addWidget(open_web)
        r3.addWidget(self.b3)
        l3.addLayout(r3)
        lay.addWidget(g3)

        # ④ LM Studio
        g4 = QGroupBox("④ 日本語で指示する（なくても使えます）")
        l4 = QHBoxLayout(g4)
        self.s4 = QLabel("")
        self.s4.setWordWrap(True)
        b4a = QPushButton("つながるか確かめる")
        b4a.clicked.connect(self.check_lms)
        b4b = QPushButton("LM Studio のページ")
        b4b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://lmstudio.ai/")))
        l4.addWidget(self.s4, 1)
        l4.addWidget(b4a)
        l4.addWidget(b4b)
        lay.addWidget(g4)

        # ⑤ テスト
        g5 = QGroupBox("⑤ ためしに1枚作る")
        l5 = QHBoxLayout(g5)
        self.s5 = QLabel("①〜③が ✅ になったら、ためしに猫の絵を1枚作ってみましょう。")
        self.s5.setWordWrap(True)
        self.b5 = QPushButton("▶ テストで1枚作る")
        self.b5.clicked.connect(self.test_generate)
        l5.addWidget(self.s5, 1)
        l5.addWidget(self.b5)
        lay.addWidget(g5)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(True)
        self.bar.setFormat("")
        lay.addWidget(self.bar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        lay.addWidget(self.log, 1)
        bottom = QHBoxLayout()
        self.never = QCheckBox("起動したときに、この画面を自動で開かない")
        self.never.setChecked(main.settings.value("setup_never", "0") == "1")
        self.cancel_b = QPushButton("中止")
        self.cancel_b.setEnabled(False)
        self.cancel_b.clicked.connect(self.cancel_work)
        close_b = QPushButton("閉じる")
        close_b.clicked.connect(self.close)
        bottom.addWidget(self.never, 1)
        bottom.addWidget(self.cancel_b)
        bottom.addWidget(close_b)
        lay.addLayout(bottom)
        self.net = QNetworkAccessManager(self)
        self.refresh()
        QTimer.singleShot(200, self.check_lms)

    # ---------- 状態の確認 ----------
    def sdcli_path(self):
        return os.path.join(SDCPP_DIR, "build", "bin", "sd-cli")

    def refresh(self):
        busy = self.busy()
        miss = missing_packages(BUILD_PKGS)
        self.s1.setText("✅ そろっています" if not miss else f"❌ 足りない部品：{' '.join(miss)}")
        self.b1.setEnabled(bool(miss) and not busy)
        cli = self.main.sd_cli.text()
        have_cli = os.path.isfile(cli) or os.path.isfile(self.sdcli_path())
        self.s2.setText(f"✅ あります：{cli if os.path.isfile(cli) else self.sdcli_path()}" if have_cli
                        else "❌ まだありません（①が済んでから押してください）")
        self.b2.setText("最新版に作り直す" if have_cli else "作る（10分ほど）")
        self.b2.setEnabled(not busy and not miss)
        mdir = self.main.models_dir.text()
        have_any = False
        for cb in self.model_checks:
            exists = os.path.isfile(os.path.join(mdir, cb.property("fname")))
            have_any |= exists
            cb.setText(("✅ " if exists else "") + cb.property("label") + ("　入っています" if exists else ""))
            cb.setEnabled(not exists and not busy)
            if exists:
                cb.setChecked(False)
        have_models = self.main.model_combo.count() > 0 and bool(self.main.model_combo.itemData(0))
        try:
            free = shutil.disk_usage(mdir if os.path.isdir(mdir) else HOME).free / 1024 ** 3
        except OSError:
            free = 0
        self.s3.setText(("✅ モデルがあります" if have_models or have_any else "❌ まだありません（まずは SDXL-Turbo がおすすめ）")
                        + f"　保存先: {mdir}（空き {free:.0f}GB）")
        self.b3.setEnabled(not busy)
        self.b5.setEnabled(not busy and have_cli and (have_models or have_any))

    def busy(self):
        return bool((self.proc and self.proc.state() != QProcess.NotRunning) or self.reply)

    def set_busy(self, on):
        self.cancel_b.setEnabled(on)
        self.refresh()

    def say(self, text):
        self.log.appendPlainText(text)

    # ---------- ① パッケージ ----------
    def install_packages(self):
        miss = missing_packages(BUILD_PKGS)
        if not miss:
            self.refresh()
            return
        if not shutil.which("pkexec"):
            self.say("pkexec がないため、ターミナルで次を実行してください:")
            self.say("sudo apt install " + " ".join(miss))
            return
        self.say(">>> 部品を入れます: " + " ".join(miss))
        self.bar.setRange(0, 0)
        self.run_proc("pkexec", ["sh", "-c", "apt-get update && apt-get install -y " + " ".join(miss)],
                      self.after_packages)

    def after_packages(self, code):
        self.bar.setRange(0, 1000)
        if code == 0:
            self.say(">>> 部品を入れ終わりました")
            self.bar.setValue(1000)
            self.bar.setFormat("① 完了")
        else:
            self.say(f">>> うまくいきませんでした（{code}）。パスワードの画面を閉じた場合は、もう一度押してください")

    # ---------- ② ビルド ----------
    def build_sdcli(self):
        if os.path.isfile(self.sdcli_path()) and QMessageBox.question(
                self, "作り直す", "sd-cli を最新版に作り直しますか？\n（今のものは作り終わるまでそのまま使えます）") != QMessageBox.Yes:
            return
        self.bar.setValue(0)
        self.bar.setFormat("② ダウンロード中…")
        self.run_proc("bash", ["-c", BUILD_SCRIPT], self.after_build)

    def after_build(self, code):
        if code == 0 and os.path.isfile(self.sdcli_path()):
            self.main.sd_cli.edit.setText(self.sdcli_path())
            self.main.save_settings()
            self.bar.setValue(1000)
            self.bar.setFormat("② 完了")
            self.say(">>> sd-cli ができました。設定にも入れておきました")
        else:
            self.bar.setFormat("② 失敗")
            self.say(f">>> 作れませんでした（{code}）。上のログの最後の20行ほどを、詳しい人に見せてください")

    # ---------- 共通：プロセス ----------
    def run_proc(self, prog, args, done):
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.on_proc_output)
        self.proc.finished.connect(lambda code, _s: (self.set_busy(False), done(code)))
        self.proc.errorOccurred.connect(
            lambda e: (self.say(f">>> {prog} を起動できませんでした"), self.set_busy(False))
            if e == QProcess.FailedToStart else None)
        self.proc.start(prog, args)
        self.set_busy(True)

    def on_proc_output(self):
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        for line in data.replace("\r", "\n").splitlines():
            if not line.strip():
                continue
            self.say(line)
            m = re.search(r"\[\s*(\d+)%\]", line)
            if m:
                pct = int(m.group(1))
                self.bar.setValue(pct * 10)
                self.bar.setFormat(f"② 組み立て中 {pct}%")
            elif "Receiving objects" in line or "Cloning" in line:
                self.bar.setFormat("② ダウンロード中…")

    # ---------- ③ モデルのダウンロード ----------
    def download_models(self):
        picks = [cb for cb in self.model_checks if cb.isChecked() and cb.isEnabled()]
        if not picks:
            QMessageBox.information(self, "モデル", "ダウンロードするモデルにチェックを入れてください。")
            return
        mdir = self.main.models_dir.text()
        os.makedirs(mdir, exist_ok=True)
        need = sum(cb.property("gb") for cb in picks) + 2
        free = shutil.disk_usage(mdir).free / 1024 ** 3
        if free < need:
            QMessageBox.warning(self, "モデル", f"空きが足りません（必要 約{need:.0f}GB、空き {free:.0f}GB）。")
            return
        self.dl_queue = [(cb.property("url"), os.path.join(mdir, cb.property("fname")), cb.property("label"))
                         for cb in picks]
        self.next_download()

    def next_download(self):
        if not self.dl_queue:
            self.say(">>> ダウンロードが終わりました")
            self.main.refresh_models()
            self.set_busy(False)
            return
        url, dest, label = self.dl_queue.pop(0)
        self.dl_dest = dest
        self.dl_label = label
        self.dl_started = datetime.now()
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        self.dl_file = open(dest + ".part", "wb")
        self.say(f">>> ダウンロード開始: {label}")
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"User-Agent", f"EgakiMado/{APP_VERSION}".encode())
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.NoLessSafeRedirectPolicy)
        self.reply = self.net.get(req)
        self.reply.readyRead.connect(self.on_dl_data)
        self.reply.downloadProgress.connect(self.on_dl_progress)
        self.reply.finished.connect(self.on_dl_finished)
        self.set_busy(True)

    def on_dl_data(self):
        if self.reply and self.dl_file:
            self.dl_file.write(bytes(self.reply.readAll()))

    def on_dl_progress(self, got, total):
        if total > 0:
            self.bar.setValue(int(got * 1000 / total))
            sec = max((datetime.now() - self.dl_started).total_seconds(), 0.1)
            speed = got / sec
            left = (total - got) / speed if speed > 0 else 0
            self.bar.setFormat(f"③ {self.dl_label[:24]}… {got / 1024 ** 3:.2f}/{total / 1024 ** 3:.2f}GB"
                               f"　{speed / 1024 ** 2:.1f}MB/秒　残り 約{fmt_time(left)}")

    def on_dl_finished(self):
        reply, self.reply = self.reply, None
        self.on_dl_data_from(reply)
        self.dl_file.close()
        self.dl_file = None
        err = reply.error()
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        reply.deleteLater()
        part = self.dl_dest + ".part"
        if err == QNetworkReply.NoError and (status in (None, 200)):
            os.replace(part, self.dl_dest)
            self.say(f">>> できました: {os.path.basename(self.dl_dest)}")
            self.bar.setValue(1000)
            self.main.refresh_models(keep=self.dl_dest)
            self.next_download()
            return
        try:
            os.remove(part)
        except OSError:
            pass
        self.bar.setValue(0)
        self.bar.setFormat("③ ダウンロードできませんでした")
        if err == QNetworkReply.OperationCanceledError:
            self.say(">>> ダウンロードを中止しました")
        else:
            self.say(f">>> ダウンロードできませんでした（{status or ''} {reply.errorString()}）。"
                     "「ブラウザで探す」から手でダウンロードして、モデルフォルダに入れてください")
        self.dl_queue = []
        self.set_busy(False)

    def on_dl_data_from(self, reply):
        if self.dl_file:
            self.dl_file.write(bytes(reply.readAll()))

    # ---------- ④ LM Studio ----------
    def check_lms(self):
        req = QNetworkRequest(QUrl(self.main.lms_base() + "/v1/models"))
        req.setTransferTimeout(3000)
        r = self.net.get(req)

        def done():
            if r.error() == QNetworkReply.NoError:
                self.s4.setText("✅ LM Studio のサーバーにつながりました。日本語で指示できます")
            else:
                self.s4.setText("— LM Studio のサーバーにつながりません。使うときは LM Studio を開いて、"
                                "「Developer」画面でサーバーを起動してください（英語でプロンプトを書くならなくても大丈夫です）")
            r.deleteLater()
        r.finished.connect(done)

    # ---------- ⑤ テスト ----------
    def test_generate(self):
        self.main.refresh_models()
        combo = self.main.model_combo
        idx = next((i for i in range(combo.count()) if "turbo" in (combo.itemData(i) or "").lower()), 0)
        combo.setCurrentIndex(idx)
        if not os.path.isfile(self.main.sd_cli.text()) and os.path.isfile(self.sdcli_path()):
            self.main.sd_cli.edit.setText(self.sdcli_path())
        self.main.init_box.set_path("")
        self.main.lora.setCurrentIndex(0)
        self.main.prompt.setPlainText("a cute cat sitting on a desk, watercolor")
        self.main.endless.setChecked(False)
        self.main.count.setValue(1)
        self.main.tabs.setCurrentIndex(0)
        self.close()
        self.main.start_batch()

    # ---------- 中止・閉じる ----------
    def cancel_work(self):
        if self.reply:
            self.reply.abort()
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.say(">>> 中止しました")

    def closeEvent(self, e):
        if self.busy():
            if QMessageBox.question(self, "閉じる", "作業中です。中止して閉じますか？") != QMessageBox.Yes:
                e.ignore()
                return
            self.cancel_work()
        self.main.settings.setValue("setup_never", "1" if self.never.isChecked() else "0")
        super().closeEvent(e)


REVIEW_PERIODS = [("最後にまとめて作った分", "batch"), ("今日", 0), ("昨日から", 1),
                  ("この7日間", 6), ("★お気に入り", "fav"), ("すべて", None)]


class ReviewDialog(QDialog):
    """作った画像を大きく1枚ずつ見返す。←→で移動、Fで★、Deleteで削除、スペースでスライドショー"""

    def __init__(self, main, period="batch"):
        super().__init__(main)
        self.main = main
        self.setWindowTitle(f"{APP_NAME} — 見返し")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.resize(1200, 850)
        self.paths, self.idx = [], 0

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.period = QComboBox()
        for label, key in REVIEW_PERIODS:
            self.period.addItem(label, key)
        self.period.currentIndexChanged.connect(self.reload)
        self.counter = QLabel("")
        self.counter.setStyleSheet("font-size:15px; font-weight:bold;")
        copy_btn = QPushButton("★をフォルダにコピー…")
        copy_btn.setToolTip("この一覧の中で★を付けた画像を、選んだフォルダにまとめてコピーします")
        copy_btn.clicked.connect(lambda: self.main.copy_favorites([p for p in self.paths if self.main.is_fav(p)]))
        top.addWidget(QLabel("見る範囲"))
        top.addWidget(self.period)
        top.addStretch(1)
        top.addWidget(self.counter)
        top.addStretch(1)
        tsumugi_btn = QPushButton("★をつむぎ窓へ")
        tsumugi_btn.setToolTip("この一覧の中で★を付けた画像を、つむぎ窓でスライドショー動画にします")
        tsumugi_btn.clicked.connect(lambda: self.main.send_to_tsumugi([p for p in self.paths if self.main.is_fav(p)]))
        top.addWidget(copy_btn)
        top.addWidget(tsumugi_btn)
        lay.addLayout(top)

        self.img = QLabel("")
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setMinimumSize(400, 400)
        self.img.setStyleSheet("background:#111; color:#aaa; border-radius:6px;")
        lay.addWidget(self.img, 1)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setMaximumHeight(90)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.info)

        bot = QHBoxLayout()
        prev_b = QPushButton("◀ 前 (←)")
        prev_b.clicked.connect(lambda: self.move(-1))
        next_b = QPushButton("次 (→) ▶")
        next_b.clicked.connect(lambda: self.move(1))
        self.fav_b = QPushButton("☆ お気に入り (F)")
        self.fav_b.clicked.connect(self.toggle_fav)
        del_b = QPushButton("🗑 削除 (Delete)")
        del_b.clicked.connect(self.delete_current)
        self.play_b = QPushButton("▶ スライドショー (スペース)")
        self.play_b.setCheckable(True)
        self.play_b.toggled.connect(self.toggle_play)
        self.interval = QSpinBox()
        self.interval.setRange(1, 30)
        self.interval.setValue(3)
        self.interval.setSuffix(" 秒ごと")
        wall_b = QPushButton("🖥 壁紙")
        wall_b.clicked.connect(lambda: self.main.set_wallpaper(self.paths[self.idx]) if self.paths else None)
        kazari_b = QPushButton("🎨 かざり窓へ")
        kazari_b.clicked.connect(lambda: self.main.send_to_kazari(self.paths[self.idx]) if self.paths else None)
        for wdg in (prev_b, next_b, self.fav_b, del_b, self.play_b, self.interval, wall_b, kazari_b):
            wdg.setFocusPolicy(Qt.NoFocus)
            bot.addWidget(wdg)
        lay.addLayout(bot)

        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.move(1, wrap=True))
        i = self.period.findData(period)
        self.period.setCurrentIndex(max(i, 0))
        self.reload()

    def reload(self, *_):
        cur = self.paths[self.idx] if self.paths else None
        self.paths = self.main.collect_images(self.period.currentData())
        self.idx = self.paths.index(cur) if cur in self.paths else 0
        self.show_current()

    def show_current(self):
        if not self.paths:
            self.img.setPixmap(QPixmap())
            self.img.setText("この範囲には画像がありません。上の「見る範囲」を変えてみてください")
            self.info.setText("")
            self.counter.setText("0枚")
            return
        self.idx = max(0, min(self.idx, len(self.paths) - 1))
        path = self.paths[self.idx]
        pix = QPixmap(path)
        if pix.isNull():
            self.img.setText(f"読み込めませんでした: {os.path.basename(path)}")
        else:
            self.img.setPixmap(pix.scaled(self.img.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        favs = sum(1 for p in self.paths if self.main.is_fav(p))
        self.counter.setText(f"{self.idx + 1} / {len(self.paths)}　（★{favs}）")
        fav = self.main.is_fav(path)
        self.fav_b.setText("★ お気に入り (F)" if fav else "☆ お気に入り (F)")
        self.info.setText(self.main.info_text(path))

    def move(self, d, wrap=False):
        if not self.paths:
            return
        n = self.idx + d
        if wrap:
            n %= len(self.paths)
        self.idx = max(0, min(n, len(self.paths) - 1))
        self.show_current()

    def toggle_fav(self):
        if self.paths:
            self.main.toggle_fav(self.paths[self.idx])
            self.show_current()

    def delete_current(self):
        if not self.paths:
            return
        path = self.paths[self.idx]
        self.main.delete_images([path])
        if not os.path.exists(path):
            self.paths.pop(self.idx)
            self.show_current()

    def toggle_play(self, on):
        self.play_b.setText("■ 止める (スペース)" if on else "▶ スライドショー (スペース)")
        if on:
            self.timer.start(self.interval.value() * 1000)
        else:
            self.timer.stop()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Right, Qt.Key_Down, Qt.Key_PageDown):
            self.move(1)
        elif k in (Qt.Key_Left, Qt.Key_Up, Qt.Key_PageUp):
            self.move(-1)
        elif k == Qt.Key_Home:
            self.idx = 0
            self.show_current()
        elif k == Qt.Key_End:
            self.idx = len(self.paths) - 1
            self.show_current()
        elif k in (Qt.Key_F, Qt.Key_S):
            self.toggle_fav()
        elif k == Qt.Key_Delete:
            self.delete_current()
        elif k == Qt.Key_Space:
            self.play_b.toggle()
        else:
            super().keyPressEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.show_current()

    def closeEvent(self, e):
        self.timer.stop()
        super().closeEvent(e)


class FlowLayout(QLayout):
    """部品（札）を、横に並べて端で折り返すレイアウト"""

    def __init__(self, parent=None, spacing=4):
        super().__init__(parent)
        self.items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        sz = QSize()
        for it in self.items:
            sz = sz.expandedTo(it.minimumSize())
        return sz

    def _do(self, rect, test):
        x, y, line_h = rect.x(), rect.y(), 0
        sp = self.spacing()
        for it in self.items:
            hint = it.sizeHint()
            if x + hint.width() > rect.right() and line_h > 0:
                x = rect.x()
                y += line_h + sp
                line_h = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + sp
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


WEIGHT_RE = re.compile(r"^\((.+):([\d.]+)\)$")


def split_phrases(text):
    """プロンプトをカンマで部品に分ける（( ) の中のカンマでは分けない）"""
    out, cur, depth = [], "", 0
    for ch in text.replace("\n", " "):
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth = max(depth - 1, 0)
        if ch == "," and depth == 0:
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def phrase_core(ph):
    """「(sunset:1.3)」→（"sunset", 1.3）"""
    m = WEIGHT_RE.match(ph)
    return (m.group(1).strip(), float(m.group(2))) if m else (ph, 1.0)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION} — 画像生成 (stable-diffusion.cpp)")
        self.resize(1250, 800)
        # 設定の保存先は前の名前（sd-gui）のまま。今までの設定をそのまま使うため
        self.settings = QSettings("iida", "sd-gui")
        self.proc = None
        self.current_out = None
        self.shown = None
        self.net = QNetworkAccessManager(self)
        self.generate_after_translate = False
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.update_progress)
        self.img_times = []

        tabs = QTabWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.build_main_tab())
        tabs.addTab(scroll, "生成")
        tabs.addTab(self.build_queue_tab(), "予約")
        tabs.addTab(self.build_settings_tab(), "設定")
        self.tabs = tabs

        # ---------- 中央：プレビュー＋ログ ----------
        center = QWidget()
        cl = QVBoxLayout(center)
        self.preview = QLabel("ここに画像が表示されます")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(400, 400)
        self.preview.setStyleSheet("background:#222; color:#aaa; border-radius:6px;")
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setMaximumHeight(80)
        self.info.setSizePolicy(self.info.sizePolicy().horizontalPolicy(), self.info.sizePolicy().Policy.Fixed)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row = QHBoxLayout()
        self.reuse_btn = QPushButton("↩ この画像の条件を入力欄に戻す")
        self.reuse_btn.setEnabled(False)
        self.reuse_btn.clicked.connect(self.reuse_conditions)
        open_btn = QPushButton("保存先フォルダを開く")
        open_btn.clicked.connect(self.open_folder)
        self.as_init_btn = QPushButton("🖼 この画像を元にする")
        self.as_init_btn.setEnabled(False)
        self.as_init_btn.clicked.connect(lambda: self.init_box.set_path(self.shown) if self.shown else None)
        self.fav_btn = QPushButton("☆ お気に入り")
        self.fav_btn.setCheckable(True)
        self.fav_btn.setEnabled(False)
        self.fav_btn.clicked.connect(lambda: self.toggle_fav(self.shown) if self.shown else None)
        self.del_btn = QPushButton("🗑 削除")
        self.del_btn.setEnabled(False)
        self.del_btn.setToolTip("表示中の画像をゴミ箱へ移します（あとで戻せます）")
        self.del_btn.clicked.connect(lambda: self.delete_images([self.shown]) if self.shown else None)
        row.addWidget(self.reuse_btn)
        row.addWidget(self.as_init_btn)
        row2 = QHBoxLayout()
        row2.addWidget(self.fav_btn)
        row2.addWidget(self.del_btn)
        row2.addWidget(open_btn)
        row3 = QHBoxLayout()
        self.up_btn = QPushButton("🔍 2倍にする")
        self.up_btn.setToolTip("表示中の画像を、くっきりしたまま2倍の大きさにします")
        self.up_btn.clicked.connect(lambda: self.upscale_image(self.shown) if self.shown else None)
        self.wall_btn = QPushButton("🖥 壁紙にする")
        self.wall_btn.clicked.connect(lambda: self.set_wallpaper(self.shown) if self.shown else None)
        self.kazari_btn = QPushButton("🎨 かざり窓へ")
        self.kazari_btn.setToolTip("表示中の画像を、かざり窓でサムネイルの背景にします")
        self.kazari_btn.clicked.connect(lambda: self.send_to_kazari(self.shown) if self.shown else None)
        self.tsumugi_btn = QPushButton("🎞 つむぎ窓へ")
        self.tsumugi_btn.setToolTip("履歴で選んだ画像（2枚以上）か、★を付けた画像を、\nつむぎ窓に送ってスライドショー動画にします")
        self.tsumugi_btn.clicked.connect(lambda: self.send_to_tsumugi())
        for b in (self.up_btn, self.wall_btn, self.kazari_btn):
            b.setEnabled(False)
            row3.addWidget(b)
        row3.addWidget(self.tsumugi_btn)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFixedHeight(130)
        cl.addWidget(self.preview, 1)
        cl.addWidget(self.info)
        cl.addLayout(row)
        cl.addLayout(row2)
        cl.addLayout(row3)
        cl.addWidget(QLabel("ログ"))
        cl.addWidget(self.log)

        # ---------- 右側：履歴 ----------
        self.history = QListWidget()
        self.history.setViewMode(QListWidget.IconMode)
        self.history.setIconSize(QSize(140, 140))
        self.history.setResizeMode(QListWidget.Adjust)
        self.history.setMinimumWidth(220)
        self.history.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.history.setContextMenuPolicy(Qt.CustomContextMenu)
        self.history.customContextMenuRequested.connect(self.history_menu)
        self.history.itemClicked.connect(lambda it: self.show_image(it.data(Qt.UserRole)))
        self.history.itemSelectionChanged.connect(self.on_history_selection)
        from PySide6.QtGui import QShortcut, QKeySequence
        QShortcut(QKeySequence.Delete, self.history, activated=lambda: self.delete_images(self.selected_paths()))
        hist_box = QWidget()
        hl = QVBoxLayout(hist_box)
        hl.setContentsMargins(0, 0, 0, 0)
        self.hist_search = QLineEdit()
        self.hist_search.setPlaceholderText("🔍 プロンプトで検索")
        self.hist_search.setClearButtonEnabled(True)
        self.hist_search.textChanged.connect(self.apply_history_filter)
        hfilter = QHBoxLayout()
        self.hist_model = QComboBox()
        self.hist_model.addItem("すべてのモデル", "")
        self.hist_model.currentIndexChanged.connect(self.apply_history_filter)
        self.hist_date = QComboBox()
        for label, days in DATE_FILTERS:
            self.hist_date.addItem(label, days)
        self.hist_date.currentIndexChanged.connect(self.apply_history_filter)
        hfilter.addWidget(self.hist_model, 1)
        hfilter.addWidget(self.hist_date)
        self.review_btn = QPushButton("🌅 見返す")
        self.review_btn.setToolTip("作った画像を大きく1枚ずつ見返します（←→で移動、Fで★、スペースでスライドショー）")
        self.review_btn.clicked.connect(lambda: self.open_review())
        self.more_btn = QPushButton("さらに読み込む")
        self.more_btn.setVisible(False)
        self.more_btn.clicked.connect(self.load_more_history)
        htool = QHBoxLayout()
        self.fav_only = QPushButton("★だけ")
        self.fav_only.setCheckable(True)
        self.fav_only.setToolTip("お気に入りだけを表示します")
        self.fav_only.toggled.connect(self.apply_history_filter)
        self.compare_btn = QPushButton("⇔ 比べる")
        self.compare_btn.setEnabled(False)
        self.compare_btn.setToolTip("Ctrl キーを押しながら2枚クリックして選び、押してください")
        self.compare_btn.clicked.connect(self.compare_selected)
        htool.addWidget(self.review_btn)
        htool.addWidget(self.fav_only)
        htool.addWidget(self.compare_btn)
        self.hist_count = QLabel("")
        self.hist_count.setStyleSheet("color:#888; font-size:11px;")
        hl.addLayout(htool)
        hl.addWidget(self.hist_search)
        hl.addLayout(hfilter)
        hl.addWidget(self.history, 1)
        hl.addWidget(self.more_btn)
        hl.addWidget(self.hist_count)

        split = QSplitter()
        split.addWidget(tabs)
        split.addWidget(center)
        split.addWidget(hist_box)
        split.setSizes([460, 560, 240])
        self.setCentralWidget(split)

        self.load_settings()
        self.load_history()

    # ================= 画面づくり =================
    def build_main_tab(self):
        w = QWidget()
        form = QFormLayout(w)

        # 日本語の指示
        self.ja = ImeTextEdit()
        self.ja.setPlaceholderText("日本語で書く 例: 机の上でくつろぐ茶トラの猫、窓から朝日")
        self.ja.setFixedHeight(70)
        jrow = QHBoxLayout()
        self.tr_btn = QPushButton("🔁 英語に変換")
        self.tr_btn.clicked.connect(lambda: self.translate(False))
        self.tr_gen_btn = QPushButton("🔁▶ 変換して生成")
        self.tr_gen_btn.clicked.connect(lambda: self.translate(True))
        jrow.addWidget(self.tr_btn)
        jrow.addWidget(self.tr_gen_btn)

        self.prompt = ImeTextEdit()
        self.prompt.setPlaceholderText("英語のプロンプト（直接書いてもOK）")
        self.prompt.setFixedHeight(80)
        self.neg = ImeTextEdit()
        self.neg.setPlaceholderText("出したくないもの 例: blurry, text, watermark")
        self.neg.setFixedHeight(50)

        # 画風ボタン（もう一度押すと解除）
        style_box = QWidget()
        grid = QGridLayout(style_box)
        grid.setContentsMargins(0, 0, 0, 0)
        self.style_buttons = []
        for i, (name, _) in enumerate(STYLES):
            b = QPushButton(name)
            b.setCheckable(True)
            b.clicked.connect(lambda checked, idx=i: self.on_style(idx, checked))
            grid.addWidget(b, i // 4, i % 4)
            self.style_buttons.append(b)

        # 名画家風ボタン（もう一度押すと解除）
        painter_box = QWidget()
        pgrid = QGridLayout(painter_box)
        pgrid.setContentsMargins(0, 0, 0, 0)
        pgrid.setSpacing(4)
        self.painter_buttons = []
        for i, (name, en) in enumerate(PAINTERS):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setToolTip(en)
            b.clicked.connect(lambda checked, idx=i: self.on_painter(idx, checked))
            pgrid.addWidget(b, i // 5, i % 5)
            self.painter_buttons.append(b)
        self.painter_box = painter_box

        self.size = QComboBox()
        self.size.addItems(SIZES)
        self.size.setEditable(True)
        self.size.setInsertPolicy(QComboBox.NoInsert)
        self.size.setToolTip("一覧から選ぶか、「1600x896」のように幅x高さを入力して Enter を押してください。\n"
                             "8の倍数にそろえます。16:9 の横長なら 1344x768 か 1024x576 がおすすめです")
        self.size.lineEdit().editingFinished.connect(self.on_size_typed)
        self.size.currentTextChanged.connect(self.update_size_label)
        self.size_info = QLabel("")
        self.size_info.setStyleSheet("color:#888;")
        self.steps = QSpinBox()
        self.steps.setRange(1, 100)
        self.cfg = QDoubleSpinBox()
        self.cfg.setRange(0.0, 30.0)
        self.cfg.setSingleStep(0.5)

        seed_box = QWidget()
        sl = QHBoxLayout(seed_box)
        sl.setContentsMargins(0, 0, 0, 0)
        self.seed = QSpinBox()
        self.seed.setRange(0, 2_147_483_647)
        self.seed_random = QCheckBox("毎回ランダム")
        self.seed_random.toggled.connect(lambda on: self.seed.setEnabled(not on))
        sl.addWidget(self.seed)
        sl.addWidget(self.seed_random)

        self.count = QSpinBox()
        self.count.setRange(1, 999)
        self.count.setSuffix(" 枚")
        self.endless = QCheckBox("止めるまで続ける")
        self.endless.setToolTip("「■ 止める」を押すまで、シードを変えながら作り続けます")
        self.endless.toggled.connect(lambda on: self.count.setEnabled(not on))
        count_box = QWidget()
        cbl = QHBoxLayout(count_box)
        cbl.setContentsMargins(0, 0, 0, 0)
        cbl.addWidget(self.count, 1)
        cbl.addWidget(self.endless)
        self.vary = QCheckBox("おまかせバリエーション")
        self.vary.setToolTip("1枚ごとに、時間帯・天気・光・雰囲気・撮り方の言葉を\nランダムに2つ選んでプロンプトに足します")
        self.vary_style = QCheckBox("画風もおまかせ")
        self.vary_style.setToolTip("画風ボタンを選んでいないとき、1枚ごとに画風もランダムに選びます")
        self.vary.toggled.connect(self.vary_style.setEnabled)
        self.vary_style.setEnabled(False)
        self.after_done = QComboBox()
        self.after_done.addItem("終わったら：何もしない", "none")
        self.after_done.addItem("終わったら：スリープ", "suspend")
        self.after_done.addItem("終わったら：シャットダウン", "poweroff")
        self.after_done.setToolTip("全部作り終わったら（失敗で止まったときも）、1分待ってから実行します。\n"
                                   "「■ 止める」で自分で止めたときは実行しません")

        self.gen_btn = QPushButton("▶ 生成する")
        self.gen_btn.setMinimumHeight(44)
        self.gen_btn.setStyleSheet("font-size:16px; font-weight:bold;")
        self.gen_btn.clicked.connect(self.start_batch)
        self.stop_btn = QPushButton("■ 止める")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        self.status = QLabel("待機中")
        self.status.setWordWrap(True)

        model_box = QWidget()
        ml = QHBoxLayout(model_box)
        ml.setContentsMargins(0, 0, 0, 0)
        self.model_combo = QComboBox()
        self.model_combo.setToolTip("設定タブの「モデルフォルダ」にあるモデルが並びます。\n"
                                    "ステップ数・CFG・サイズ・種類はモデルごとに覚えておきます")
        self.model_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model_combo.setMinimumContentsLength(14)
        self.model_combo.currentIndexChanged.connect(self.on_model_changed)
        model_refresh = QPushButton("↻")
        model_refresh.setToolTip("モデルフォルダを読み直す")
        model_refresh.setFixedWidth(36)
        model_refresh.clicked.connect(lambda: self.refresh_models())
        self.kind_combo = QComboBox()
        for k, kd in KINDS.items():
            self.kind_combo.addItem(kd["label"], k)
        self.kind_combo.setToolTip("アニメ：日本語をタグ形式に変換し、アニメ用の品質タグを付けます\n"
                                   "写真：写真用の品質の言葉とネガティブを付けます")
        self.kind_combo.currentIndexChanged.connect(self.on_kind_changed)
        ml.addWidget(self.model_combo, 1)
        ml.addWidget(model_refresh)
        ml.addWidget(self.kind_combo)
        self.kind = "general"
        self._applying_model = False
        self.quality_tags = QCheckBox("品質タグとおすすめネガティブを自動で付ける")
        self.quality_tags.setToolTip("種類が「アニメ」「写真」のときに、きれいに描くための言葉を自動で足します")

        form.addRow("モデル", model_box)
        form.addRow("日本語で指示", self.ja)
        form.addRow("", self._wrap(jrow))
        form.addRow("プロンプト", self.prompt)

        # 部品（札）：プロンプトを日本語の札にして並べる
        self.chip_area = QWidget()
        self.chip_flow = FlowLayout(self.chip_area)
        chip_scroll = QScrollArea()
        chip_scroll.setWidgetResizable(True)
        chip_scroll.setWidget(self.chip_area)
        chip_scroll.setMaximumHeight(118)
        chip_scroll.setMinimumHeight(40)
        chip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        chip_scroll.setFrameShape(QScrollArea.StyledPanel)
        chip_tools = QHBoxLayout()
        add_chip = QPushButton("＋ 部品を足す")
        add_chip.setToolTip("日本語で書いた言葉を英語にして、プロンプトの最後に足します")
        add_chip.clicked.connect(self.chip_add)
        self.chip_ja_btn = QPushButton("🔤 日本語にする")
        self.chip_ja_btn.setToolTip("部品の英語を、ローカルAIで日本語に訳して表示します")
        self.chip_ja_btn.clicked.connect(lambda: self.chips_translate(force=True))
        chip_hint = QLabel("札をクリックすると、書き直す・消す・強める・並べ替えができます")
        chip_hint.setStyleSheet("color:#888; font-size:11px;")
        chip_hint.setWordWrap(True)
        chip_tools.addWidget(add_chip)
        chip_tools.addWidget(self.chip_ja_btn)
        chip_tools.addWidget(chip_hint, 1)
        chip_box = QWidget()
        cbx = QVBoxLayout(chip_box)
        cbx.setContentsMargins(0, 0, 0, 0)
        cbx.setSpacing(3)
        cbx.addWidget(chip_scroll)
        cbx.addLayout(chip_tools)
        form.addRow("部品", chip_box)

        # 直したいこと：日本語で書くと、その部分だけ英語を書き換える
        fix_row = QHBoxLayout()
        self.fix_req = QLineEdit()
        self.fix_req.setPlaceholderText("直したいこと（例：空を夕焼けに／犬を猫に／人を消す／もっと明るく）")
        self.fix_req.returnPressed.connect(self.fix_prompt)
        self.fix_btn = QPushButton("✏ 英語を直す")
        self.fix_btn.clicked.connect(self.fix_prompt)
        self.undo_btn = QPushButton("↶ 戻す")
        self.undo_btn.setToolTip("プロンプトを、直す前に戻します")
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self.prompt_undo)
        fix_row.addWidget(self.fix_req, 1)
        fix_row.addWidget(self.fix_btn)
        fix_row.addWidget(self.undo_btn)
        form.addRow("直したいこと", self._wrap(fix_row))

        self.prompt_history = []
        self.ja_cache = {}
        self.chip_timer = QTimer(self)
        self.chip_timer.setSingleShot(True)
        self.chip_timer.setInterval(500)
        self.chip_timer.timeout.connect(self.rebuild_chips)
        self.prompt.textChanged.connect(self.chip_timer.start)
        helper_box = QWidget()
        hb = QHBoxLayout(helper_box)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(4)
        for title, words in PROMPT_HELPERS:
            tb = QToolButton()
            tb.setText(title)
            tb.setPopupMode(QToolButton.InstantPopup)
            tb.setToolTip("選ぶとプロンプトの最後に英語の言葉を足します")
            menu = QMenu(tb)
            for ja, en in words:
                act = menu.addAction(f"{ja}　（{en}）")
                act.triggered.connect(lambda _c=False, e=en: self.add_words(e))
            tb.setMenu(menu)
            hb.addWidget(tb)
        hb.addStretch(1)
        form.addRow("言葉を足す", helper_box)

        tpl_box = QWidget()
        tl = QHBoxLayout(tpl_box)
        tl.setContentsMargins(0, 0, 0, 0)
        self.tpl_combo = QComboBox()
        self.tpl_combo.setToolTip("保存したテンプレートを選ぶと、日本語の指示・プロンプト・ネガティブ・画風が入ります")
        self.tpl_combo.activated.connect(self.apply_template)
        tpl_save = QPushButton("保存")
        tpl_save.setToolTip("今の日本語の指示・プロンプト・ネガティブ・画風に名前を付けて保存します")
        tpl_save.clicked.connect(self.save_template)
        tpl_del = QPushButton("削除")
        tpl_del.clicked.connect(self.delete_template)
        tl.addWidget(self.tpl_combo, 1)
        tl.addWidget(tpl_save)
        tl.addWidget(tpl_del)
        form.addRow("テンプレート", tpl_box)
        form.addRow("ネガティブ", self.neg)
        form.addRow("画風", style_box)
        form.addRow("画家風", self.painter_box)
        form.addRow("", self.quality_tags)

        lora_box = QWidget()
        ll = QGridLayout(lora_box)
        ll.setContentsMargins(0, 0, 0, 0)
        self.lora = QComboBox()
        self.lora.setToolTip("設定タブの「LoRAフォルダ」にある .safetensors が並びます")
        self.lora.currentIndexChanged.connect(self.on_lora_changed)
        lora_refresh = QPushButton("↻")
        lora_refresh.setToolTip("LoRAフォルダを読み直す")
        lora_refresh.setFixedWidth(36)
        lora_refresh.clicked.connect(self.refresh_loras)
        self.lora_weight = QDoubleSpinBox()
        self.lora_weight.setRange(0.1, 1.5)
        self.lora_weight.setSingleStep(0.1)
        self.lora_weight.setValue(0.8)
        self.lora_weight.setPrefix("強さ ")
        self.lora_trigger = QLineEdit()
        self.lora_trigger.setPlaceholderText("トリガーワード（例: Rene Magritte Style）")
        self.lora_trigger.editingFinished.connect(self.remember_trigger)
        ll.addWidget(self.lora, 0, 0)
        ll.addWidget(lora_refresh, 0, 1)
        ll.addWidget(self.lora_weight, 0, 2)
        ll.addWidget(self.lora_trigger, 1, 0, 1, 3)
        form.addRow("LoRA", lora_box)
        size_box = QWidget()
        szl = QVBoxLayout(size_box)
        szl.setContentsMargins(0, 0, 0, 0)
        szl.setSpacing(2)
        szl.addWidget(self.size)
        szl.addWidget(self.size_info)
        form.addRow("サイズ", size_box)
        form.addRow("ステップ数", self.steps)
        form.addRow("CFGスケール", self.cfg)
        form.addRow("シード", seed_box)
        form.addRow("枚数", count_box)
        vary_box = QWidget()
        vbl = QHBoxLayout(vary_box)
        vbl.setContentsMargins(0, 0, 0, 0)
        vbl.addWidget(self.vary)
        vbl.addWidget(self.vary_style)
        vbl.addStretch(1)
        form.addRow("", vary_box)
        self.init_box = InitImageBox(self.on_init_changed)
        self.strength = QDoubleSpinBox()
        self.strength.setRange(0.05, 1.0)
        self.strength.setSingleStep(0.05)
        self.strength.setValue(0.6)
        self.strength.setToolTip("小さいほど元の画像に近く、大きいほどプロンプトに沿って大きく変わります")
        srow = QHBoxLayout()
        srow.addWidget(self.strength)
        hint = QLabel("0.3少し / 0.6ほどよく / 0.85大きく")
        hint.setStyleSheet("color:#888;")
        srow.addWidget(hint)
        form.addRow("元の画像", self.init_box)
        self.strength_row = self._wrap(srow)
        form.addRow("変化の強さ", self.strength_row)
        self.strength_row.setEnabled(False)
        btns = QHBoxLayout()
        btns.addWidget(self.gen_btn, 3)
        btns.addWidget(self.stop_btn, 1)
        form.addRow("寝る前に", self.after_done)
        form.addRow(self._wrap(btns))
        qrow = QHBoxLayout()
        self.queue_add_btn = QPushButton("＋ 予約に追加")
        self.queue_add_btn.setToolTip("今の設定（モデル・プロンプト・枚数など）を予約リストに入れます。\n"
                                      "いくつか入れてから「予約」タブで順番に実行できます")
        self.queue_add_btn.clicked.connect(self.queue_add)
        self.queue_run_btn2 = QPushButton("▶ 予約を実行")
        self.queue_run_btn2.clicked.connect(self.queue_run)
        qrow.addWidget(self.queue_add_btn, 1)
        qrow.addWidget(self.queue_run_btn2, 1)
        form.addRow(self._wrap(qrow))
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFormat("")
        self.progress.setTextVisible(True)
        self.eta = QLabel("")
        self.eta.setStyleSheet("color:#888;")
        form.addRow(self.progress)
        form.addRow(self.eta)
        form.addRow(self.status)
        self.steps.valueChanged.connect(self.remember_model_settings)
        self.cfg.valueChanged.connect(self.remember_model_settings)
        self.size.currentIndexChanged.connect(self.remember_model_settings)
        return w

    def open_setup(self):
        dlg = SetupDialog(self)
        dlg.show()

    def maybe_open_setup(self):
        if self.settings.value("setup_never", "0") == "1":
            return
        no_cli = not os.path.isfile(self.sd_cli.text())
        no_model = not self.model_path()
        if no_cli or no_model:
            self.open_setup()

    def build_queue_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        note = QLabel("「生成」タブで設定を決めて「＋ 予約に追加」を押すと、ここに並びます。\n"
                      "上から順番に作ります。寝る前に「生成」タブの「寝る前に」でスリープを選んでおくと、"
                      "全部終わったあとにスリープします。")
        note.setWordWrap(True)
        note.setStyleSheet("color:#666;")
        self.queue_list = QListWidget()
        self.queue_list.setWordWrap(True)
        self.queue_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.queue_list.itemDoubleClicked.connect(lambda it: self.queue_load(self.queue_list.row(it)))
        r1 = QHBoxLayout()
        up = QPushButton("↑ 上へ")
        up.clicked.connect(lambda: self.queue_move(-1))
        down = QPushButton("↓ 下へ")
        down.clicked.connect(lambda: self.queue_move(1))
        load = QPushButton("↩ 入力欄に戻す")
        load.setToolTip("選んだ予約の設定を「生成」タブに戻します（直して追加し直すとき）")
        load.clicked.connect(lambda: self.queue_load(self.queue_list.currentRow()))
        for b in (up, down, load):
            r1.addWidget(b)
        r2 = QHBoxLayout()
        dele = QPushButton("削除")
        dele.clicked.connect(self.queue_delete)
        clear_done = QPushButton("終わったものを消す")
        clear_done.clicked.connect(self.queue_clear_done)
        clear_all = QPushButton("全部消す")
        clear_all.clicked.connect(self.queue_clear_all)
        for b in (dele, clear_done, clear_all):
            r2.addWidget(b)
        self.queue_run_btn = QPushButton("▶ 予約を順番に実行")
        self.queue_run_btn.setMinimumHeight(44)
        self.queue_run_btn.setStyleSheet("font-size:16px; font-weight:bold;")
        self.queue_run_btn.clicked.connect(self.queue_run)
        self.queue_status = QLabel("")
        self.queue_status.setWordWrap(True)
        lay.addWidget(note)
        lay.addWidget(self.queue_list, 1)
        lay.addLayout(r1)
        lay.addLayout(r2)
        lay.addWidget(self.queue_run_btn)
        lay.addWidget(self.queue_status)
        self.queue = []
        self.queue_running = False
        return w

    # ================= 予約リスト =================
    def snapshot_job(self):
        st = self.current_style()
        return {
            "model": self.model_path(),
            "kind": self.kind,
            "japanese": self.ja.toPlainText().strip(),
            "prompt": self.prompt.toPlainText().strip(),
            "negative": self.neg.toPlainText().strip(),
            "style": STYLES[st][0] if st >= 0 else "",
            "painter": PAINTERS[self.current_painter()][0] if self.current_painter() >= 0 else "",
            "quality_tags": self.quality_tags.isChecked(),
            "lora": self.lora.currentData() or "",
            "lora_weight": round(self.lora_weight.value(), 2),
            "lora_trigger": self.lora_trigger.text().strip(),
            "size": self.size_text(),
            "steps": self.steps.value(),
            "cfg": round(self.cfg.value(), 2),
            "seed_random": self.seed_random.isChecked(),
            "seed": self.seed.value(),
            "count": self.count.value(),
            "vary": self.vary.isChecked(),
            "vary_style": self.vary_style.isChecked(),
            "init_image": self.init_box.path,
            "strength": round(self.strength.value(), 2),
            "status": "",
        }

    def apply_job(self, job):
        model = job.get("model", "")
        i = self.model_combo.findData(model)
        if i < 0:
            for j in range(self.model_combo.count()):
                if os.path.basename(self.model_combo.itemData(j) or "") == os.path.basename(model):
                    i = j
                    break
        if i >= 0:
            self.model_combo.setCurrentIndex(i)
        self._applying_model = True
        self.set_kind(job.get("kind", "general"))
        self.ja.setPlainText(job.get("japanese", ""))
        self.prompt.setPlainText(job.get("prompt", ""))
        self.neg.setPlainText(job.get("negative", ""))
        for k, b in enumerate(self.style_buttons):
            b.setChecked(STYLES[k][0] == job.get("style"))
        self.set_painter_by_name(job.get("painter", ""))
        self.quality_tags.setChecked(bool(job.get("quality_tags", True)))
        if job.get("lora"):
            self.refresh_loras(keep=job["lora"])
            self.lora_weight.setValue(float(job.get("lora_weight", 0.8)))
            self.lora_trigger.setText(job.get("lora_trigger", ""))
        else:
            self.lora.setCurrentIndex(0)
        init = job.get("init_image", "")
        self.init_box.set_path(init if init and os.path.isfile(init) else "")
        self.strength.setValue(float(job.get("strength", 0.6)))
        if self.size.findText(job.get("size", "")) < 0 and job.get("size"):
            self.size.addItem(job["size"])
        self.size.setCurrentText(job.get("size", self.size.currentText()))
        self.steps.setValue(int(job.get("steps", self.steps.value())))
        self.cfg.setValue(float(job.get("cfg", self.cfg.value())))
        self.seed_random.setChecked(bool(job.get("seed_random", True)))
        self.seed.setValue(int(job.get("seed", 42)))
        self.endless.setChecked(False)
        self.count.setValue(int(job.get("count", 1)))
        self.vary.setChecked(bool(job.get("vary")))
        self.vary_style.setChecked(bool(job.get("vary_style")))
        self._applying_model = False

    def job_problem(self, job):
        if not job.get("prompt"):
            return "プロンプトが空です"
        if not os.path.isfile(job.get("model", "")):
            return f"モデルが見つかりません（{os.path.basename(job.get('model', ''))}）"
        if job.get("lora") and not os.path.isfile(os.path.join(self.lora_dir.text(), job["lora"] + ".safetensors")):
            return f"LoRAが見つかりません（{job['lora']}）"
        return ""

    def queue_add(self):
        if self.endless.isChecked():
            QMessageBox.information(self, "予約", "「止めるまで続ける」は予約に入れられません。枚数を決めてから追加してください。")
            return
        if not self.prompt.toPlainText().strip():
            if self.ja.toPlainText().strip():
                QMessageBox.information(self, "予約", "先に「🔁 英語に変換」を押して、プロンプトを作ってから追加してください。")
            else:
                QMessageBox.information(self, "予約", "プロンプトを入れてから追加してください。")
            return
        job = self.snapshot_job()
        problem = self.job_problem(job)
        if problem:
            QMessageBox.warning(self, "予約", problem)
            return
        self.queue.append(job)
        self.queue_save()
        self.queue_refresh()
        self.status.setText(f"予約に追加しました（{len(self.queue)}件目）")

    def queue_summary(self, n, job):
        mark = {"done": "✅", "run": "▶", "fail": "⚠", "skip": "⏭", "stop": "⏸"}.get(job.get("status"), "⏳")
        text = job.get("japanese") or job.get("prompt", "")
        text = text[:60] + ("…" if len(text) > 60 else "")
        model = os.path.splitext(os.path.basename(job.get("model", "")))[0]
        extra = []
        if job.get("style"):
            extra.append(job["style"])
        if job.get("painter"):
            extra.append(job["painter"] + "風")
        if job.get("lora"):
            extra.append(f"LoRA {job['lora']}")
        if job.get("vary"):
            extra.append("おまかせ")
        if job.get("init_image"):
            extra.append("元画像あり")
        note = f"\n　　{job['note']}" if job.get("note") else ""
        return (f"{mark} {n}. {text}\n　　{model}・{job.get('count', 1)}枚・{job.get('size')}・"
                f"{job.get('steps')}ステップ" + (f"・{'・'.join(extra)}" if extra else "") + note)

    def queue_refresh(self):
        cur = self.queue_list.currentRow()
        self.queue_list.clear()
        for n, job in enumerate(self.queue, 1):
            self.queue_list.addItem(self.queue_summary(n, job))
        if 0 <= cur < self.queue_list.count():
            self.queue_list.setCurrentRow(cur)
        waiting = [j for j in self.queue if j.get("status") not in ("done", "skip")]
        total = sum(int(j.get("count", 1)) for j in waiting)
        label = f"▶ 予約を実行（{len(waiting)}件・{total}枚）" if waiting else "▶ 予約を実行"
        self.queue_run_btn2.setText(label)
        if not self.queue_running:
            self.queue_run_btn.setText("▶ 予約を順番に実行" + (f"（{len(waiting)}件・{total}枚）" if waiting else ""))
        if hasattr(self, "tabs"):
            self.tabs.setTabText(self.tabs.indexOf(self.queue_list.parentWidget()),
                                 f"予約（{len(waiting)}）" if waiting else "予約")

    def queue_save(self):
        self.settings.setValue("queue", json.dumps(self.queue, ensure_ascii=False))

    def queue_load_saved(self):
        try:
            self.queue = json.loads(self.settings.value("queue", "[]"))
        except ValueError:
            self.queue = []
        for j in self.queue:
            if j.get("status") == "run":
                j["status"] = "stop"
        self.queue_refresh()

    def queue_move(self, d):
        r = self.queue_list.currentRow()
        n = r + d
        if self.queue_running or r < 0 or not 0 <= n < len(self.queue):
            return
        self.queue[r], self.queue[n] = self.queue[n], self.queue[r]
        self.queue_save()
        self.queue_refresh()
        self.queue_list.setCurrentRow(n)

    def queue_load(self, r):
        if 0 <= r < len(self.queue) and not self.queue_running:
            self.apply_job(self.queue[r])
            self.tabs.setCurrentIndex(0)
            self.status.setText(f"予約 {r + 1} の設定を入力欄に戻しました")

    def queue_delete(self):
        if self.queue_running:
            return
        rows = sorted({self.queue_list.row(it) for it in self.queue_list.selectedItems()}, reverse=True)
        for r in rows:
            self.queue.pop(r)
        self.queue_save()
        self.queue_refresh()

    def queue_clear_done(self):
        if self.queue_running:
            return
        self.queue = [j for j in self.queue if j.get("status") not in ("done", "skip")]
        self.queue_save()
        self.queue_refresh()

    def queue_clear_all(self):
        if self.queue_running or not self.queue:
            return
        if QMessageBox.question(self, "予約", f"予約 {len(self.queue)}件を全部消しますか？") != QMessageBox.Yes:
            return
        self.queue = []
        self.queue_save()
        self.queue_refresh()

    def queue_run(self):
        if self.queue_running or (self.proc and self.proc.state() != QProcess.NotRunning):
            return
        waiting = [j for j in self.queue if j.get("status") not in ("done", "skip")]
        if not waiting:
            QMessageBox.information(self, "予約", "予約がありません。「生成」タブで「＋ 予約に追加」を押して入れてください。")
            return
        if not os.path.isfile(self.sd_cli.text()):
            QMessageBox.warning(self, "確認", f"sd-cli が見つかりません:\n{self.sd_cli.text()}\n「設定」タブで指定してください。")
            return
        for j in waiting:
            j["status"], j["note"] = "", ""
        self.queue_backup = self.snapshot_job()
        self.queue_running = True
        self.queue_started = datetime.now()
        self.queue_made = 0
        self.queue_run_btn.setEnabled(False)
        self.queue_run_btn2.setEnabled(False)
        self.queue_add_btn.setEnabled(False)
        self.log.appendPlainText(f"\n########## 予約を実行します（{len(waiting)}件）##########")
        self.queue_next()

    def queue_next(self):
        if not self.queue_running:
            return
        idx = next((k for k, j in enumerate(self.queue) if j.get("status") in ("", None, "stop", "fail")
                    and not j.get("_tried")), None)
        if idx is None:
            self.queue_finish()
            return
        job = self.queue[idx]
        job["_tried"] = True
        problem = self.job_problem(job)
        if problem:
            job["status"], job["note"] = "skip", f"飛ばしました：{problem}"
            self.log.appendPlainText(f"[予約 {idx + 1}] {problem} → 飛ばします")
            self.queue_save()
            self.queue_refresh()
            QTimer.singleShot(500, self.queue_next)
            return
        self.queue_idx = idx
        job["status"] = "run"
        self.queue_save()
        self.queue_refresh()
        self.apply_job(job)
        waiting = sum(1 for j in self.queue if not j.get("_tried"))
        self.queue_status.setText(f"予約 {idx + 1} を実行中（このあと {waiting}件）")
        self.log.appendPlainText(f"\n########## 予約 {idx + 1}/{len(self.queue)} ##########")
        self.start_batch()

    def queue_job_finished(self, msg):
        job = self.queue[self.queue_idx]
        self.queue_made += getattr(self, "done_count", 0)
        if self.user_stopped:
            job["status"], job["note"] = "stop", f"止めました（{self.done_count}枚）"
            self.queue_finish(stopped=True)
            return
        if self.done_count == 0:
            job["status"], job["note"] = "fail", msg
        else:
            job["status"] = "done"
            job["note"] = f"{self.done_count}枚" + (f"（失敗 {self.failed_count}枚）" if self.failed_count else "")
        self.queue_save()
        self.queue_refresh()
        QTimer.singleShot(5000, self.queue_next)

    def queue_finish(self, stopped=False):
        self.queue_running = False
        for j in self.queue:
            j.pop("_tried", None)
        self.queue_save()
        self.queue_run_btn.setEnabled(True)
        self.queue_run_btn2.setEnabled(True)
        self.queue_add_btn.setEnabled(True)
        if getattr(self, "queue_backup", None):
            self.apply_job(self.queue_backup)
        self.queue_refresh()
        total_sec = (datetime.now() - self.queue_started).total_seconds()
        if stopped:
            self.queue_status.setText("予約の実行を止めました")
            return
        done = sum(1 for j in self.queue if j.get("status") == "done")
        msg = f"予約をすべて終えました（{done}件・{self.queue_made}枚、{fmt_time(total_sec)}）"
        self.queue_status.setText(msg)
        self.status.setText(msg)
        self.log.appendPlainText(f"########## {msg} ##########")
        self.notify(APP_NAME, msg)
        self.schedule_after_action()

    def build_settings_tab(self):
        w = QWidget()
        form = QFormLayout(w)
        self.sd_cli = PathRow(DEFAULT_SD_CLI)
        self.models_dir = PathRow(DEFAULT_MODELS_DIR, pick_dir=True)
        self.models_dir.edit.editingFinished.connect(lambda: self.refresh_models())
        self.outdir = PathRow(DEFAULT_OUT, pick_dir=True)
        self.outdir.edit.editingFinished.connect(lambda: self.load_history())
        self.lms_url = QLineEdit(DEFAULT_LMS_URL)
        mrow = QHBoxLayout()
        self.lms_model = QComboBox()
        self.lms_model.setEditable(True)
        self.lms_model.setToolTip("空欄なら LM Studio で読み込み中のモデルを自動で使います")
        refresh = QPushButton("一覧を取得")
        refresh.clicked.connect(self.fetch_models)
        mrow.addWidget(self.lms_model, 1)
        mrow.addWidget(refresh)

        form.addRow(QLabel("<b>画像生成</b>"))
        form.addRow("sd-cli", self.sd_cli)
        form.addRow("モデルフォルダ", self.models_dir)
        form.addRow("保存先", self.outdir)
        self.lora_dir = PathRow(DEFAULT_LORA_DIR, pick_dir=True)
        self.lora_dir.edit.editingFinished.connect(self.refresh_loras)
        form.addRow("LoRAフォルダ", self.lora_dir)
        self.notify_done = QCheckBox("生成が終わったら、デスクトップ通知と音で知らせる")
        form.addRow("", self.notify_done)
        self.date_folders = QCheckBox("保存先の中に日付ごとのフォルダ（例: 2026-12-04）を作って保存する")
        form.addRow("", self.date_folders)
        self.up_method = QComboBox()
        self.up_method.addItem("おまかせ（使えれば拡大専用のAI）", "auto")
        self.up_method.addItem("拡大専用のAI（ESRGAN・速い・形を変えない）", "esrgan")
        self.up_method.addItem("AIで描き込みながら拡大（遅い・細部が増える）", "ai")
        form.addRow("2倍にする方法", self.up_method)
        self.up_model = PathRow("")
        self.up_model.edit.setPlaceholderText("空欄なら モデルフォルダ/upscale/RealESRGAN_x4plus.pth")
        form.addRow("拡大専用のAI", self.up_model)
        self.up_caps = QLabel("")
        self.up_caps.setWordWrap(True)
        self.up_caps.setStyleSheet("color:#888;")
        up_check = QPushButton("sd-cli が対応しているか調べる")
        up_check.clicked.connect(self.show_upscale_caps)
        form.addRow("", up_check)
        form.addRow("", self.up_caps)
        setup_btn = QPushButton("🧰 はじめての準備を開く（sd-cli・モデルの用意）")
        setup_btn.clicked.connect(self.open_setup)
        form.addRow("", setup_btn)
        form.addRow(QLabel(""))
        form.addRow(QLabel("<b>日本語→英語の変換（LM Studio）</b>"))
        form.addRow("サーバーURL", self.lms_url)
        form.addRow("LLMモデル", self._wrap(mrow))
        self.auto_unload = QCheckBox("変換が終わったらLLMを外してメモリを空ける")
        self.lms_cli = PathRow(DEFAULT_LMS_CLI)
        form.addRow("", self.auto_unload)
        form.addRow("lms コマンド", self.lms_cli)
        note = QLabel(
            "LM Studio の「Developer」画面でサーバーを起動しておいてください\n"
            "（ターミナルなら  lms server start ）。"
        )
        note.setWordWrap(True)
        form.addRow(note)
        return w

    @staticmethod
    def _wrap(layout):
        box = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        box.setLayout(layout)
        return box

    # ================= 画風 =================
    def on_style(self, idx, checked):
        for i, b in enumerate(self.style_buttons):
            if i != idx:
                b.setChecked(False)

    def current_style(self):
        for i, b in enumerate(self.style_buttons):
            if b.isChecked():
                return i
        return -1

    def size_text(self):
        """今のサイズを「幅x高さ」で返す（手で入力されたものもそろえる）"""
        return normalize_size(self.size.currentText()) or "1024x1024"

    def on_size_typed(self):
        norm = normalize_size(self.size.currentText())
        if not norm:
            self.status.setText("サイズは「1344x768」のように、幅x高さで入力してください")
            norm = "1024x1024"
        if self.size.findText(norm) < 0:
            self.size.addItem(norm)
        self.size.setCurrentText(norm)
        self.remember_model_settings()

    def update_size_label(self, *_):
        norm = normalize_size(self.size.currentText())
        if norm and hasattr(self, "size_info"):
            w, h = map(int, norm.split("x"))
            self.size_info.setText(size_label(w, h))

    def on_painter(self, idx, checked):
        for i, b in enumerate(self.painter_buttons):
            if i != idx:
                b.setChecked(False)
        if checked:
            self.status.setText(f"画家風：{PAINTERS[idx][0]}（プロンプトの先頭に足します）")

    def current_painter(self):
        for i, b in enumerate(self.painter_buttons):
            if b.isChecked():
                return i
        return -1

    def set_painter_by_name(self, name):
        for i, b in enumerate(self.painter_buttons):
            b.setChecked(bool(name) and PAINTERS[i][0] == name)

    # ================= モデル =================
    def model_settings_all(self):
        try:
            return json.loads(self.settings.value("model_settings", "{}"))
        except ValueError:
            return {}

    def settings_for_model(self, path):
        saved = self.model_settings_all().get(os.path.basename(path))
        base = guess_model_defaults(path)
        if saved:
            base.update(saved)
        return base

    def refresh_models(self, keep=None):
        cur = keep if isinstance(keep, str) and keep else self.model_combo.currentData()
        d = self.models_dir.text()
        paths = []
        if os.path.isdir(d):
            paths = sorted(
                os.path.join(d, f) for f in os.listdir(d)
                if f.lower().endswith(MODEL_EXT) and os.path.isfile(os.path.join(d, f))
            )
        for extra in self.extra_models():
            if os.path.isfile(extra) and extra not in paths:
                paths.append(extra)
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for pth in paths:
            self.model_combo.addItem(os.path.splitext(os.path.basename(pth))[0], pth)
            self.model_combo.setItemData(self.model_combo.count() - 1, pth, Qt.ToolTipRole)
        if not paths:
            self.model_combo.addItem("（モデルがありません：設定タブでフォルダを指定）", "")
        i = self.model_combo.findData(cur) if cur else -1
        if i < 0 and cur:
            for j in range(self.model_combo.count()):
                if os.path.basename(self.model_combo.itemData(j) or "") == os.path.basename(cur):
                    i = j
                    break
        self.model_combo.setCurrentIndex(max(i, 0))
        self.model_combo.blockSignals(False)
        self.on_model_changed()

    def extra_models(self):
        """モデルフォルダの外にあるモデル（前の版で指定していたもの）"""
        try:
            return json.loads(self.settings.value("extra_models", "[]"))
        except ValueError:
            return []

    def on_model_changed(self, *_):
        path = self.model_combo.currentData() or ""
        if not path:
            return
        st = self.settings_for_model(path)
        self._applying_model = True
        if self.size.findText(st["size"]) < 0:
            self.size.addItem(st["size"])
        self.size.setCurrentText(st["size"])
        self.steps.setValue(int(st["steps"]))
        self.cfg.setValue(float(st["cfg"]))
        self.set_kind(st.get("kind", "general"))
        self._applying_model = False
        self.status.setText(
            f"モデル: {self.model_combo.currentText()}（{st['steps']}ステップ / CFG {st['cfg']} / {st['size']}）"
        )

    def on_kind_changed(self, *_):
        self.set_kind(self.kind_combo.currentData() or "general", from_combo=True)
        self.remember_model_settings()

    def set_kind(self, kind, from_combo=False):
        if kind not in KINDS:
            kind = "general"
        self.kind = kind
        if not from_combo:
            self.kind_combo.blockSignals(True)
            self.kind_combo.setCurrentIndex(max(self.kind_combo.findData(kind), 0))
            self.kind_combo.blockSignals(False)
        kd = KINDS[kind]
        self.quality_tags.setEnabled(bool(kd["quality"] or kd["negative"]))
        self.ja.setPlaceholderText(
            "日本語で書く 例: 銀髪で青い目の女の子、制服、桜の下で笑っている" if kd["tags"]
            else "日本語で書く 例: 机の上でくつろぐ茶トラの猫、窓から朝日"
        )

    def remember_model_settings(self, *_):
        if self._applying_model:
            return
        path = self.model_combo.currentData() or ""
        if not path:
            return
        allm = self.model_settings_all()
        allm[os.path.basename(path)] = {
            "steps": self.steps.value(),
            "cfg": round(self.cfg.value(), 2),
            "size": self.size_text(),
            "kind": self.kind,
        }
        self.settings.setValue("model_settings", json.dumps(allm, ensure_ascii=False))

    def migrate_old_presets(self):
        """v1.2までの「高速/アニメ/写真」3ボタンの設定を、モデルごとの設定に引き継ぐ"""
        s = self.settings
        if s.value("migrated_models", "") == "1":
            return
        old = {"model": ("turbo", 4, 1.0, "512x512"), "anime_model": ("anime", 25, 5.0, "832x1216"),
               "photo_model": ("photo", 30, 5.0, "1024x1024")}
        allm = self.model_settings_all()
        extras = self.extra_models()
        mdir = os.path.realpath(self.models_dir.text())
        for key, (preset, steps, cfg, size) in old.items():
            pth = s.value(key, "")
            if not pth or not os.path.isfile(pth):
                continue
            allm.setdefault(os.path.basename(pth), {
                "steps": steps, "cfg": cfg, "size": size, "kind": OLD_PRESET_TO_KIND[preset]})
            if os.path.realpath(os.path.dirname(pth)) != mdir and pth not in extras:
                extras.append(pth)
        s.setValue("model_settings", json.dumps(allm, ensure_ascii=False))
        s.setValue("extra_models", json.dumps(extras, ensure_ascii=False))
        old_preset = s.value("preset", "")
        if old_preset in old_map_keys():
            s.setValue("model_file", s.value({"turbo": "model", "anime": "anime_model",
                                              "photo": "photo_model"}[old_preset], ""))
        s.setValue("migrated_models", "1")

    def on_init_changed(self, p):
        if not hasattr(self, "strength_row"):
            return
        self.strength_row.setEnabled(bool(p))
        if p:
            self.match_size_to_image(p)
            self.status.setText("元の画像を設定しました。プロンプトで「どう変えたいか」を書いてください")

    def match_size_to_image(self, p):
        """元画像の縦横比にいちばん近いサイズを、今のサイズと同じくらいの大きさから選ぶ"""
        img = QImage(p)
        if img.isNull():
            return
        ratio = img.width() / img.height()
        cw, ch = map(int, self.size_text().split("x"))
        area = cw * ch
        candidates = []
        for t in SIZES:
            w, h = map(int, t.split("x"))
            if 0.6 * area <= w * h <= 1.7 * area:
                candidates.append((abs((w / h) - ratio), t))
        if candidates:
            # 元画像に合わせた一時的な変更なので、モデルの設定としては覚えない
            self._applying_model = True
            self.size.setCurrentText(min(candidates)[1])
            self._applying_model = False

    # ================= LoRA =================
    def refresh_loras(self, keep=None):
        cur = keep if isinstance(keep, str) else self.lora.currentData()
        d = self.lora_dir.text()
        files = []
        if os.path.isdir(d):
            files = sorted(f for f in os.listdir(d) if f.lower().endswith(".safetensors"))
        self.lora.blockSignals(True)
        self.lora.clear()
        self.lora.addItem("なし", "")
        for f in files:
            self.lora.addItem(os.path.splitext(f)[0], os.path.splitext(f)[0])
        i = self.lora.findData(cur) if cur else 0
        self.lora.setCurrentIndex(max(i, 0))
        self.lora.blockSignals(False)
        self.on_lora_changed()

    def lora_triggers(self):
        try:
            return json.loads(self.settings.value("lora_triggers", "{}"))
        except ValueError:
            return {}

    def remember_trigger(self):
        name = self.lora.currentData()
        if not name:
            return
        t = self.lora_triggers()
        t[name] = self.lora_trigger.text().strip()
        self.settings.setValue("lora_triggers", json.dumps(t, ensure_ascii=False))

    def on_lora_changed(self, *_):
        name = self.lora.currentData()
        on = bool(name)
        self.lora_weight.setEnabled(on)
        self.lora_trigger.setEnabled(on)
        self.lora_trigger.setText(self.lora_triggers().get(name, "") if on else "")

    def model_path(self):
        return self.model_combo.currentData() or ""

    def use_quality(self):
        kd = KINDS[self.kind]
        return bool(kd["quality"] or kd["negative"]) and self.quality_tags.isChecked()

    def full_prompt(self, extra_words=None, style_idx=None, painter_idx=None):
        p = self.prompt.toPlainText().strip()
        pi = self.current_painter() if painter_idx is None else painter_idx
        if pi >= 0:
            # 画家の名前は先頭のほうが効きやすい
            p = f"{PAINTERS[pi][1]}, {p}"
        i = self.current_style() if style_idx is None else style_idx
        if i >= 0:
            p = f"{p}, {STYLES[i][1]}"
        if extra_words:
            have = p.lower()
            add = [w for w in extra_words if w.lower() not in have]
            if add:
                p = f"{p}, {', '.join(add)}"
        if self.use_quality() and KINDS[self.kind]["quality"]:
            p = f"{p}, {KINDS[self.kind]['quality']}"
        name = self.lora.currentData()
        if name:
            trig = self.lora_trigger.text().strip()
            if trig and trig.lower() not in p.lower():
                p = f"{trig}, {p}"
            p = f"{p} <lora:{name}:{self.lora_weight.value():.2f}>"
        return p

    def full_negative(self):
        n = self.neg.toPlainText().strip()
        extra = KINDS[self.kind]["negative"]
        if self.use_quality() and extra:
            n = f"{n}, {extra}" if n else extra
        return n

    # ================= プロンプト補助・テンプレート =================
    def add_words(self, words):
        cur = self.prompt.toPlainText().strip().rstrip(",").strip()
        have = {x.strip().lower() for x in cur.split(",")}
        new = [w.strip() for w in words.split(",") if w.strip().lower() not in have]
        if not new:
            self.status.setText(f"「{words}」はもう入っています")
            return
        self.prompt.setPlainText(", ".join(([cur] if cur else []) + new))
        self.status.setText(f"プロンプトに「{', '.join(new)}」を足しました")

    def templates(self):
        try:
            return json.loads(self.settings.value("templates", "{}"))
        except ValueError:
            return {}

    def refresh_templates(self, select=None):
        self.tpl_combo.blockSignals(True)
        self.tpl_combo.clear()
        self.tpl_combo.addItem("（テンプレートを選ぶ）", "")
        for name in sorted(self.templates()):
            self.tpl_combo.addItem(name, name)
        if select:
            self.tpl_combo.setCurrentIndex(max(self.tpl_combo.findData(select), 0))
        self.tpl_combo.blockSignals(False)

    def save_template(self):
        if not (self.prompt.toPlainText().strip() or self.ja.toPlainText().strip()):
            QMessageBox.information(self, "テンプレート", "日本語の指示かプロンプトを入れてから保存してください。")
            return
        cur = self.tpl_combo.currentData() or ""
        name, ok = QInputDialog.getText(self, "テンプレートを保存", "名前を付けてください:", text=cur)
        name = name.strip()
        if not ok or not name:
            return
        t = self.templates()
        if name in t and name != cur and QMessageBox.question(
                self, "上書きの確認", f"「{name}」はもうあります。上書きしますか？") != QMessageBox.Yes:
            return
        st = self.current_style()
        t[name] = {
            "japanese": self.ja.toPlainText().strip(),
            "prompt": self.prompt.toPlainText().strip(),
            "negative": self.neg.toPlainText().strip(),
            "style": STYLES[st][0] if st >= 0 else "",
            "painter": PAINTERS[self.current_painter()][0] if self.current_painter() >= 0 else "",
        }
        self.settings.setValue("templates", json.dumps(t, ensure_ascii=False))
        self.refresh_templates(select=name)
        self.status.setText(f"テンプレート「{name}」を保存しました")

    def apply_template(self, *_):
        name = self.tpl_combo.currentData()
        t = self.templates().get(name or "")
        if not t:
            return
        self.ja.setPlainText(t.get("japanese", ""))
        self.prompt.setPlainText(t.get("prompt", ""))
        self.neg.setPlainText(t.get("negative", ""))
        for i, b in enumerate(self.style_buttons):
            b.setChecked(STYLES[i][0] == t.get("style"))
        self.set_painter_by_name(t.get("painter", ""))
        self.status.setText(f"テンプレート「{name}」を読み込みました")

    def delete_template(self):
        name = self.tpl_combo.currentData()
        if not name:
            return
        if QMessageBox.question(self, "削除の確認", f"テンプレート「{name}」を削除しますか？") != QMessageBox.Yes:
            return
        t = self.templates()
        t.pop(name, None)
        self.settings.setValue("templates", json.dumps(t, ensure_ascii=False))
        self.refresh_templates()

    # ================= LM Studio で翻訳 =================
    def lms_base(self):
        return self.lms_url.text().strip().rstrip("/")

    def fetch_models(self):
        req = QNetworkRequest(QUrl(self.lms_base() + "/v1/models"))
        req.setTransferTimeout(5000)
        reply = self.net.get(req)
        reply.finished.connect(lambda: self.on_models(reply))

    def on_models(self, reply):
        if reply.error() != QNetworkReply.NoError:
            QMessageBox.warning(self, "LM Studio", f"つながりませんでした:\n{reply.errorString()}\n\nサーバーが起動しているか確認してください。")
            reply.deleteLater()
            return
        try:
            data = json.loads(bytes(reply.readAll()).decode("utf-8"))
            ids = [m["id"] for m in data.get("data", []) if "embed" not in m["id"].lower()]
        except Exception:
            ids = []
        cur = self.lms_model.currentText()
        self.lms_model.clear()
        self.lms_model.addItem("")
        self.lms_model.addItems(ids)
        self.lms_model.setCurrentText(cur)
        self.status.setText(f"LLMモデルを{len(ids)}個見つけました")
        reply.deleteLater()

    # ================= ローカルAIに頼む（共通） =================
    def lms_chat(self, system, user, done, max_tokens=1024):
        """LM Studio に1回たずねて、答え（文字）を done(text, error) に渡す"""
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": 0.2, "max_tokens": max_tokens, "stream": False}
        model = self.lms_model.currentText().strip()
        if model:
            body["model"] = model
        req = QNetworkRequest(QUrl(self.lms_base() + "/v1/chat/completions"))
        req.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        req.setTransferTimeout(180000)
        reply = self.net.post(req, QByteArray(json.dumps(body).encode("utf-8")))

        def finished():
            raw = bytes(reply.readAll()).decode("utf-8", errors="replace")
            err = reply.errorString() if reply.error() != QNetworkReply.NoError else ""
            reply.deleteLater()
            text = ""
            if not err:
                try:
                    text = json.loads(raw)["choices"][0]["message"].get("content") or ""
                except (ValueError, KeyError, IndexError):
                    err = "答えを読み取れませんでした"
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
            text = re.sub(r"<think>.*", "", text, flags=re.S).strip()
            if not err and not text:
                err = "答えが空でした（考えるタイプのモデルだと起きることがあります）"
            done(text, err)
        reply.finished.connect(finished)

    # ================= 直したいこと =================
    def push_prompt_history(self):
        cur = self.prompt.toPlainText()
        if not self.prompt_history or self.prompt_history[-1] != cur:
            self.prompt_history.append(cur)
            self.prompt_history = self.prompt_history[-30:]
        self.undo_btn.setEnabled(True)

    def prompt_undo(self):
        if not self.prompt_history:
            return
        self.prompt.setPlainText(self.prompt_history.pop())
        self.undo_btn.setEnabled(bool(self.prompt_history))
        self.status.setText("プロンプトを1つ前に戻しました")

    def set_prompt_with_undo(self, text):
        self.push_prompt_history()
        self.prompt.setPlainText(text)

    def fix_prompt(self):
        req = self.fix_req.text().strip()
        cur = self.prompt.toPlainText().strip()
        if not req:
            QMessageBox.information(self, "直したいこと", "「空を夕焼けに」のように、直したいことを日本語で書いてください。")
            return
        if not cur:
            QMessageBox.information(self, "直したいこと", "先にプロンプトを作ってください（「英語に変換」など）。")
            return
        self.fix_btn.setEnabled(False)
        self.status.setText(f"「{req}」に合わせて英語を直しています…")
        user = f"Current prompt:\n{cur}\n\nRequested change (Japanese):\n{req}"
        self.lms_chat(EDIT_SYSTEM, user, lambda text, err: self.on_fixed(req, cur, text, err), max_tokens=1500)

    def on_fixed(self, req, before, text, err):
        self.fix_btn.setEnabled(True)
        if err:
            self.status.setText("直せませんでした")
            QMessageBox.warning(self, "直したいこと", f"ローカルAIで直せませんでした：{err}\n\n"
                                "LM Studio のサーバーが起動しているか確かめてください。")
            return
        text = " ".join(text.strip().strip('"').strip("「」").split())
        text = re.sub(r"^(prompt|Prompt|Edited prompt)\s*:\s*", "", text)
        new = ", ".join(dict.fromkeys(split_phrases(text)))  # 同じ部品の重なりだけ取る
        if not new:
            self.status.setText("直せませんでした（答えが空でした）")
            return
        old_set = {p.lower() for p in split_phrases(before)}
        new_set = {p.lower() for p in split_phrases(new)}
        added = [p for p in split_phrases(new) if p.lower() not in old_set]
        removed = [p for p in split_phrases(before) if p.lower() not in new_set]
        if not added and not removed:
            self.status.setText("変わったところがありませんでした。言い方を変えてみてください")
            return
        self.set_prompt_with_undo(new)
        self.fix_req.clear()
        self.log.appendPlainText(f"[直す] {req}")
        if added:
            self.log.appendPlainText("  足した: " + ", ".join(added))
        if removed:
            self.log.appendPlainText("  消した: " + ", ".join(removed))
        self.status.setText(f"「{req}」に直しました（足した {len(added)}・消した {len(removed)}）。気に入らなければ「↶ 戻す」")
        self.chips_translate()

    # ================= 部品（札） =================
    def load_ja_cache(self):
        try:
            self.ja_cache = json.loads(self.settings.value("ja_cache", "{}"))
        except ValueError:
            self.ja_cache = {}
        for _t, words in PROMPT_HELPERS:          # 「言葉を足す」の言葉は最初から日本語がわかる
            for ja, en in words:
                for part in en.split(","):
                    self.ja_cache.setdefault(part.strip().lower(), ja)
        for name, en in STYLES:
            self.ja_cache.setdefault(en.lower(), f"{name}（画風）")

    def save_ja_cache(self):
        if len(self.ja_cache) > 3000:   # 大きくなりすぎたら古いものから捨てる
            self.ja_cache = dict(list(self.ja_cache.items())[-2000:])
        self.settings.setValue("ja_cache", json.dumps(self.ja_cache, ensure_ascii=False))

    def chip_label(self, ph):
        core, w = phrase_core(ph)
        ja = self.ja_cache.get(core.lower())
        label = ja or core
        if w > 1.0:
            label = "⬆ " + label
        elif w < 1.0:
            label = "⬇ " + label
        return label, bool(ja)

    def rebuild_chips(self):
        while self.chip_flow.count():
            it = self.chip_flow.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        phrases = split_phrases(self.prompt.toPlainText())
        for i, ph in enumerate(phrases):
            label, has_ja = self.chip_label(ph)
            b = QToolButton()
            b.setText(label)
            b.setToolTip(ph)
            b.setStyleSheet(
                "QToolButton{border:1px solid #9ab; border-radius:10px; padding:2px 8px;"
                f"background:{'#eef6ff' if has_ja else '#f4f4f4'};}}"
                "QToolButton:hover{background:#dbeaff;}")
            b.clicked.connect(lambda _c=False, idx=i, btn=b: self.chip_menu(idx, btn))
            self.chip_flow.addWidget(b)
        self.chip_area.updateGeometry()
        missing = [ph for ph in phrases if not self.ja_cache.get(phrase_core(ph)[0].lower())]
        self.chip_ja_btn.setText(f"🔤 日本語にする（{len(missing)}）" if missing else "🔤 日本語にする")

    def chip_set(self, phrases):
        self.set_prompt_with_undo(", ".join(phrases))

    def chip_menu(self, idx, btn):
        phrases = split_phrases(self.prompt.toPlainText())
        if not 0 <= idx < len(phrases):
            return
        ph = phrases[idx]
        core, w = phrase_core(ph)
        menu = QMenu(self)
        title = menu.addAction(f"「{core}」")
        title.setEnabled(False)
        a_edit = menu.addAction("✏ 日本語で書き直す…")
        menu.addSeparator()
        a_up = menu.addAction("⬆ 強める")
        a_norm = menu.addAction("＝ ふつうに戻す")
        a_norm.setEnabled(w != 1.0)
        a_down = menu.addAction("⬇ 弱める")
        menu.addSeparator()
        a_front = menu.addAction("⏮ いちばん前へ（よく効くように）")
        a_prev = menu.addAction("◀ 1つ前へ")
        a_next = menu.addAction("▶ 1つ後ろへ")
        a_prev.setEnabled(idx > 0)
        a_front.setEnabled(idx > 0)
        a_next.setEnabled(idx < len(phrases) - 1)
        menu.addSeparator()
        a_del = menu.addAction("✕ 消す")
        act = menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))
        if act is None:
            return
        if act == a_del:
            phrases.pop(idx)
        elif act in (a_up, a_down, a_norm):
            nw = 1.0 if act == a_norm else round(w + (0.2 if act == a_up else -0.2), 1)
            nw = min(max(nw, 0.4), 1.8)
            phrases[idx] = core if abs(nw - 1.0) < 0.01 else f"({core}:{nw})"
        elif act == a_front:
            phrases.insert(0, phrases.pop(idx))
        elif act == a_prev:
            phrases[idx - 1], phrases[idx] = phrases[idx], phrases[idx - 1]
        elif act == a_next:
            phrases[idx + 1], phrases[idx] = phrases[idx], phrases[idx + 1]
        elif act == a_edit:
            cur_ja = self.ja_cache.get(core.lower(), "")
            ja, ok = QInputDialog.getText(self, "部品を書き直す",
                                          f"「{cur_ja or core}」を、どう書き直しますか？（日本語でOK）", text=cur_ja)
            if ok and ja.strip():
                self.chip_translate_one(ja.strip(), lambda en: self.chip_replace(idx, en, w, ja.strip()))
            return
        self.chip_set(phrases)

    def chip_replace(self, idx, en, weight, ja):
        phrases = split_phrases(self.prompt.toPlainText())
        if not 0 <= idx < len(phrases):
            return
        news = split_phrases(en)
        if abs(weight - 1.0) > 0.01 and len(news) == 1:
            news = [f"({news[0]}:{weight})"]
        if len(news) == 1:
            self.ja_cache[phrase_core(news[0])[0].lower()] = ja
            self.save_ja_cache()
        phrases[idx:idx + 1] = news
        self.chip_set(phrases)
        self.status.setText(f"「{ja}」に書き直しました")
        self.chips_translate()

    def chip_add(self):
        ja, ok = QInputDialog.getText(self, "部品を足す", "足したい言葉を日本語で書いてください（例：赤い傘、雪が降っている）")
        if ok and ja.strip():
            def done(en):
                phrases = split_phrases(self.prompt.toPlainText())
                news = [p for p in split_phrases(en) if p.lower() not in {x.lower() for x in phrases}]
                if len(news) == 1:
                    self.ja_cache[news[0].lower()] = ja.strip()
                    self.save_ja_cache()
                self.chip_set(phrases + news)
                self.status.setText(f"「{ja.strip()}」を足しました")
                self.chips_translate()
            self.chip_translate_one(ja.strip(), done)

    def chip_translate_one(self, ja, then):
        system = PHRASE_TAG_SYSTEM if KINDS[self.kind]["tags"] else PHRASE_SYSTEM
        self.status.setText(f"「{ja}」を英語にしています…")

        def done(text, err):
            if err:
                QMessageBox.warning(self, "部品", f"英語にできませんでした：{err}")
                self.status.setText("英語にできませんでした")
                return
            en = " ".join(text.strip().strip('"').strip("「」").split())
            en = re.sub(r"^(phrase|Phrase|tags|Tags)\s*:\s*", "", en).rstrip(".")
            if en:
                then(en)
        self.lms_chat(system, ja, done, max_tokens=300)

    def chips_translate(self, force=False):
        """札の英語を日本語に訳す（訳したものは覚えておき、次からは聞かない）"""
        phrases = split_phrases(self.prompt.toPlainText())
        cores = list(dict.fromkeys(phrase_core(p)[0] for p in phrases))
        missing = [c for c in cores if not self.ja_cache.get(c.lower())]
        if not missing:
            if force:
                self.status.setText("部品はもう全部日本語になっています")
            return
        if getattr(self, "_ja_busy", False):
            return
        self._ja_busy = True
        self.chip_ja_btn.setEnabled(False)

        def done(text, err):
            self._ja_busy = False
            self.chip_ja_btn.setEnabled(True)
            if err:
                if force:
                    QMessageBox.warning(self, "部品", f"日本語にできませんでした：{err}\n"
                                        "LM Studio のサーバーが起動しているか確かめてください。")
                return
            lines = [re.sub(r"^\s*(\d+[.)、:]|[-・*])\s*", "", ln).strip() for ln in text.splitlines()]
            lines = [ln for ln in lines if ln]
            for en, ja in zip(missing, lines):
                if ja and not re.search(r"[A-Za-z]{4,}", ja):
                    self.ja_cache[en.lower()] = ja[:30]
            self.save_ja_cache()
            self.rebuild_chips()
        self.lms_chat(TO_JA_SYSTEM, "\n".join(missing), done, max_tokens=800)

    def translate(self, then_generate):
        ja = self.ja.toPlainText().strip()
        if not ja:
            QMessageBox.information(self, "確認", "「日本語で指示」に内容を書いてください。")
            return
        self.generate_after_translate = then_generate
        body = {
            "messages": [
                {"role": "system", "content": TAG_SYSTEM if KINDS[self.kind]["tags"] else TRANSLATE_SYSTEM},
                {"role": "user", "content": ja},
            ],
            "temperature": 0.3,
            "max_tokens": 2048,
            "stream": False,
        }
        model = self.lms_model.currentText().strip()
        if model:
            body["model"] = model
        req = QNetworkRequest(QUrl(self.lms_base() + "/v1/chat/completions"))
        req.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        req.setTransferTimeout(180000)
        self.tr_btn.setEnabled(False)
        self.tr_gen_btn.setEnabled(False)
        self.status.setText("LM Studio で英語に変換中…")
        reply = self.net.post(req, QByteArray(json.dumps(body).encode("utf-8")))
        reply.finished.connect(lambda: self.on_translated(reply))

    def on_translated(self, reply):
        self.tr_btn.setEnabled(True)
        self.tr_gen_btn.setEnabled(True)
        raw = bytes(reply.readAll()).decode("utf-8", errors="replace")
        if reply.error() != QNetworkReply.NoError:
            self.status.setText("変換に失敗しました")
            QMessageBox.warning(
                self, "LM Studio",
                f"変換できませんでした:\n{reply.errorString()}\n{raw[:300]}\n\n"
                "LM Studio のサーバーが起動していて、LLMが読み込まれているか確認してください。",
            )
            reply.deleteLater()
            return
        reply.deleteLater()
        try:
            msg = json.loads(raw)["choices"][0]["message"]
            text = msg.get("content") or ""
            thought = msg.get("reasoning_content") or msg.get("reasoning") or ""
        except Exception:
            self.status.setText("変換結果を読み取れませんでした")
            self.log.appendPlainText(raw[:1000])
            return
        # 考える系モデルの <think>…</think> や余計な記号を取り除く
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
        text = re.sub(r"<think>.*", "", text, flags=re.S)  # 考えている途中で終わった場合
        text = text.strip().strip('"').strip("「」").strip()
        text = re.sub(r"^(prompt|Prompt)\s*:\s*", "", text)
        if not text.strip(" ,"):
            self.status.setText("変換できませんでした（LLMの答えが空でした）")
            self.log.appendPlainText(
                "[変換] 答えが空でした。" + ("考える途中で文字数の上限に達した可能性があります。" if thought else "")
            )
            QMessageBox.warning(
                self, "変換できませんでした",
                "LLMから答えが返ってきませんでした。\n\n"
                "「考える」タイプのモデル（Thinking版など）では、考えるだけで終わってしまうことがあります。\n"
                "設定タブの「LLMモデル」を qwen/qwen3-4b-2507 のような\n"
                "考えないタイプ（Instruct版）にすると安定します。",
            )
            return
        before = len(text.split(","))
        text = tidy_prompt(text, tags=KINDS[self.kind]["tags"])
        if before > len(text.split(",")):
            self.log.appendPlainText(f"[整理] {before}個のフレーズを{len(text.split(','))}個に短くしました")
        self.set_prompt_with_undo(text)
        self.status.setText("英語に変換しました")
        QTimer.singleShot(0, self.chips_translate)
        self.log.appendPlainText(f"[変換] {text}")
        if self.auto_unload.isChecked():
            self.unload_llm(then_generate=self.generate_after_translate)
        elif self.generate_after_translate:
            self.start_batch()

    def unload_llm(self, then_generate):
        """lms unload --all で LM Studio のモデルを外す（サーバーは動いたまま）"""
        lms = self.lms_cli.text()
        if not os.path.isfile(lms):
            lms = "lms"  # PATH にあればそれを使う
        self.status.setText("LLMを外してメモリを空けています…")
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)

        def done(code=0, _s=None):
            out = bytes(p.readAll()).decode("utf-8", errors="replace").strip()
            if out:
                self.log.appendPlainText(f"[lms] {out}")
            if code == 0:
                self.status.setText("英語に変換し、LLMを外しました")
            else:
                self.status.setText("LLMを外せませんでした（設定タブの lms コマンドを確認）")
            if then_generate:
                self.start_batch()

        def failed(err):
            if err == QProcess.FailedToStart:
                self.log.appendPlainText("lms コマンドが見つかりません。設定タブで場所を指定してください。")
                done(1)

        p.finished.connect(done)
        p.errorOccurred.connect(failed)
        p.start(lms, ["unload", "--all"])

    # ================= 設定の保存・読み込み =================
    def load_settings(self):
        s = self.settings
        self.ja.setPlainText(s.value("ja", ""))
        self.prompt.setPlainText(s.value("prompt", "a cute cat sitting on a desk"))
        self.neg.setPlainText(s.value("neg", ""))
        st = int(s.value("style", -1))
        if 0 <= st < len(self.style_buttons):
            self.style_buttons[st].setChecked(True)
        pt = int(s.value("painter", -1))
        if 0 <= pt < len(self.painter_buttons):
            self.painter_buttons[pt].setChecked(True)
        self.seed.setValue(int(s.value("seed", 42)))
        self.seed_random.setChecked(s.value("seed_random", "true") == "true")
        self.count.setValue(int(s.value("count", 1)))
        self.sd_cli.edit.setText(s.value("sd_cli", DEFAULT_SD_CLI))
        self.models_dir.edit.setText(s.value("models_dir", DEFAULT_MODELS_DIR))
        self.quality_tags.setChecked(s.value("quality_tags", "true") == "true")
        self.outdir.edit.setText(s.value("outdir", DEFAULT_OUT))
        self.lms_url.setText(s.value("lms_url", DEFAULT_LMS_URL))
        self.lms_model.setCurrentText(s.value("lms_model", ""))
        self.auto_unload.setChecked(s.value("auto_unload", "true") == "true")
        self.notify_done.setChecked(s.value("notify_done", "true") == "true")
        self.date_folders.setChecked(s.value("date_folders", "true") == "true")
        self.up_method.setCurrentIndex(max(self.up_method.findData(s.value("up_method", "auto")), 0))
        self.up_model.edit.setText(s.value("up_model", ""))
        self.endless.setChecked(s.value("endless", "false") == "true")
        self.vary.setChecked(s.value("vary", "false") == "true")
        self.vary_style.setChecked(s.value("vary_style", "false") == "true")
        # スリープ・シャットダウンは毎回選び直す（うっかり防止のため保存しない）
        self.lms_cli.edit.setText(s.value("lms_cli", DEFAULT_LMS_CLI))
        self.lora_dir.edit.setText(s.value("lora_dir", DEFAULT_LORA_DIR))
        self.lora_weight.setValue(float(s.value("lora_weight", 0.8)))
        self.refresh_loras(keep=s.value("lora", ""))
        self.refresh_templates()
        self.load_ja_cache()
        self.rebuild_chips()
        self.migrate_old_presets()
        QTimer.singleShot(0, self.queue_load_saved)
        QTimer.singleShot(400, self.maybe_open_setup)
        self.refresh_models(keep=s.value("model_file", ""))

    def save_settings(self):
        s = self.settings
        s.setValue("ja", self.ja.toPlainText())
        s.setValue("prompt", self.prompt.toPlainText())
        s.setValue("neg", self.neg.toPlainText())
        s.setValue("style", self.current_style())
        s.setValue("painter", self.current_painter())
        s.setValue("seed", self.seed.value())
        s.setValue("seed_random", "true" if self.seed_random.isChecked() else "false")
        s.setValue("count", self.count.value())
        s.setValue("sd_cli", self.sd_cli.edit.text())
        s.setValue("models_dir", self.models_dir.edit.text())
        s.setValue("model_file", self.model_path())
        s.setValue("quality_tags", "true" if self.quality_tags.isChecked() else "false")
        s.setValue("outdir", self.outdir.edit.text())
        s.setValue("lms_url", self.lms_url.text())
        s.setValue("lms_model", self.lms_model.currentText())
        s.setValue("auto_unload", "true" if self.auto_unload.isChecked() else "false")
        s.setValue("notify_done", "true" if self.notify_done.isChecked() else "false")
        s.setValue("date_folders", "true" if self.date_folders.isChecked() else "false")
        s.setValue("up_method", self.up_method.currentData())
        s.setValue("up_model", self.up_model.edit.text())
        s.setValue("endless", "true" if self.endless.isChecked() else "false")
        s.setValue("vary", "true" if self.vary.isChecked() else "false")
        s.setValue("vary_style", "true" if self.vary_style.isChecked() else "false")
        s.setValue("lms_cli", self.lms_cli.edit.text())
        s.setValue("lora_dir", self.lora_dir.edit.text())
        s.setValue("lora", self.lora.currentData() or "")
        s.setValue("lora_weight", self.lora_weight.value())

    def closeEvent(self, e):
        self.save_settings()
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(2000)
        super().closeEvent(e)

    # ================= 生成 =================
    def start_batch(self):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            return
        if self.upscaling():
            QMessageBox.information(self, "確認", "いま画像を2倍にしています。終わってから生成してください。")
            return
        if not self.prompt.toPlainText().strip():
            QMessageBox.warning(self, "確認", "プロンプトを入力してください（日本語なら「英語に変換」を押してください）。")
            return
        if not os.path.isfile(self.sd_cli.text()):
            QMessageBox.warning(self, "確認", f"sd-cli が見つかりません:\n{self.sd_cli.text()}\n「設定」タブで指定してください。")
            return
        if not os.path.isfile(self.model_path()):
            QMessageBox.warning(self, "確認", "モデルが見つかりません。\n"
                                "設定タブの「モデルフォルダ」にモデル（.safetensors）を置いて、↻ を押してください。")
            return
        name = self.lora.currentData()
        if name and not os.path.isfile(os.path.join(self.lora_dir.text(), name + ".safetensors")):
            QMessageBox.warning(self, "確認", f"LoRAファイルが見つかりません:\n{name}.safetensors")
            return
        self.remember_trigger()
        os.makedirs(self.outdir.text(), exist_ok=True)
        self.save_settings()
        self.cancel_after_action()
        self.is_endless = self.endless.isChecked()
        self.batch_total = 0 if self.is_endless else self.count.value()
        self.remaining = 1  # 動いている間は 1（止めたら 0）
        self.done_count = 0
        self.failed_count = 0
        self.consec_fail = 0
        self.slot = 0
        self.retry_used = False
        self.user_stopped = False
        self.base_seed = random.randint(0, 2_147_483_647) if self.seed_random.isChecked() else self.seed.value()
        self.batch_started = datetime.now()
        self.batch_id = self.batch_started.strftime("%Y%m%d_%H%M%S")
        # 日付フォルダ：一晩の分が同じフォルダに入るよう、始めた日の日付を使う
        self.batch_dir = (os.path.join(self.outdir.text(), self.batch_started.strftime("%Y-%m-%d"))
                          if self.date_folders.isChecked() else self.outdir.text())
        self.img_times = []
        self.pick_variation()
        self.tick.start()
        self.gen_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.run_one()

    def pick_variation(self):
        """おまかせバリエーション：この1枚に足す言葉と画風を決める（やり直しのときは同じものを使う）"""
        self.slot_words, self.slot_word_labels, self.slot_style, self.slot_painter = [], [], None, None
        if not self.vary.isChecked():
            return
        for title, words in random.sample(PROMPT_HELPERS, 2):
            ja, en = random.choice(words)
            self.slot_words.append(en)
            self.slot_word_labels.append(ja)
        if self.vary_style.isChecked() and self.current_style() < 0 and self.current_painter() < 0:
            # 画風か画家風のどちらかを、おまかせで選ぶ
            if random.random() < 0.5:
                self.slot_style = random.randrange(len(STYLES))
            else:
                self.slot_painter = random.randrange(len(PAINTERS))

    def slot_label(self):
        return f"{self.slot + 1}枚目" if self.is_endless else f"{self.slot + 1}/{self.batch_total}"

    def run_one(self):
        try:
            free_gb = shutil.disk_usage(self.outdir.text()).free / 1024 ** 3
        except OSError:
            free_gb = 999
        if free_gb < MIN_FREE_GB:
            self.finish_batch(f"保存先の空きが少なくなったので止めました（残り {free_gb:.1f}GB）")
            return
        seed = (self.base_seed + self.slot) % 2_147_483_647
        w, h = self.size_text().split("x")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_dir = self.batch_dir
        os.makedirs(save_dir, exist_ok=True)
        self.current_out = os.path.join(save_dir, f"{stamp}_s{seed}.png")
        full = self.full_prompt(extra_words=self.slot_words, style_idx=self.slot_style,
                                painter_idx=self.slot_painter)
        pi = self.current_painter() if self.slot_painter is None else self.slot_painter
        neg = self.full_negative()
        st = self.current_style() if self.slot_style is None else self.slot_style
        self.current_meta = {
            "japanese": self.ja.toPlainText().strip(),
            "prompt": self.prompt.toPlainText().strip(),
            "style": STYLES[st][0] if st >= 0 else "",
            "painter": PAINTERS[pi][0] if pi >= 0 else "",
            "full_prompt": full,
            "negative": self.neg.toPlainText().strip(),
            "full_negative": neg,
            "kind": self.kind,
            "quality_tags": self.use_quality(),
            "width": int(w),
            "height": int(h),
            "steps": self.steps.value(),
            "cfg_scale": self.cfg.value(),
            "seed": seed,
            "variation": self.slot_word_labels,
            "model": os.path.basename(self.model_path()),
            "created": datetime.now().isoformat(timespec="seconds"),
            "batch_id": self.batch_id,
        }
        init_src = self.init_box.path
        prepared = None
        if init_src:
            in_dir = os.path.join(self.outdir.text(), ".inputs")
            os.makedirs(in_dir, exist_ok=True)
            prepared = os.path.join(in_dir, f"{stamp}_s{seed}_input.png")
            if not prepare_init_image(init_src, int(w), int(h), prepared):
                self.finish_batch(f"元の画像を読み込めませんでした: {init_src}")
                return
            self.current_meta["init_image"] = init_src
            self.current_meta["strength"] = self.strength.value()
        args = [
            "-m", self.model_path(),
            "-p", full,
            "-W", w, "-H", h,
            "--steps", str(self.steps.value()),
            "--cfg-scale", str(self.cfg.value()),
            "-s", str(seed),
            "-o", self.current_out,
        ]
        if neg:
            args += ["-n", neg]
        if prepared:
            args += ["-i", prepared, "--strength", f"{self.strength.value():.2f}"]
        if self.lora.currentData():
            args += ["--lora-model-dir", self.lora_dir.text()]
            self.current_meta["lora"] = self.lora.currentData()
            self.current_meta["lora_weight"] = round(self.lora_weight.value(), 2)
            self.current_meta["lora_trigger"] = self.lora_trigger.text().strip()

        again = "（やり直し）" if self.retry_used else ""
        self.status.setText(f"生成中… {self.slot_label()}{again}（シード {seed}）")
        self.log.appendPlainText(f"\n===== {self.slot_label()}{again}  seed={seed} =====\n{full}")
        if self.slot_word_labels or self.slot_style is not None or self.slot_painter is not None:
            vs = "・".join(self.slot_word_labels
                          + ([STYLES[self.slot_style][0]] if self.slot_style is not None else [])
                          + ([PAINTERS[self.slot_painter][0] + "風"] if self.slot_painter is not None else []))
            self.log.appendPlainText(f"[おまかせ] {vs}")
        if prepared:
            self.log.appendPlainText(f"[元画像] {init_src}（変化の強さ {self.strength.value():.2f}）")
        self.started_at = datetime.now()
        self.phase = "load"
        self.step_cur, self.step_total, self.sec_per_it = 0, 0, None
        self.sampling_started_at = None
        self.last_output_at = datetime.now()
        self.update_progress()

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.on_output)
        self.proc.finished.connect(self.on_finished)
        self.proc.errorOccurred.connect(self.on_error)
        self.proc.start(self.sd_cli.text(), args)

    def on_output(self):
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        data = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", data)  # 進捗バーの制御文字を消す
        self.last_output_at = datetime.now()
        for line in data.replace("\r", "\n").splitlines():
            if not line.strip():
                continue
            m = STEP_RE.search(line)
            if m:
                n, total, rate, unit = int(m.group(1)), int(m.group(2)), float(m.group(3)), m.group(4)
                if self.sampling_started_at is None:
                    self.sampling_started_at = datetime.now()
                self.step_cur, self.step_total = n, total
                if rate > 0:
                    self.sec_per_it = rate if unit == "s/it" else 1.0 / rate
                self.phase = "decode" if n >= total else "sample"
                self.update_progress()
                # 進捗バーの行はログに毎回出すと長くなるので、最後の1行だけ出す
                if n < total:
                    continue
            self.log.appendPlainText(line)

    def on_error(self, err):
        if err == QProcess.FailedToStart:
            self.log.appendPlainText("sd-cli を起動できませんでした。パスと実行権限を確認してください。")
            self.remaining = 0
            self.finish_batch("起動に失敗しました")

    def on_finished(self, code, _status):
        sec = (datetime.now() - self.started_at).total_seconds()
        if code == 0 and os.path.isfile(self.current_out):
            self.current_meta["seconds"] = round(sec, 1)
            try:
                with open(self.meta_path(self.current_out), "w", encoding="utf-8") as f:
                    json.dump(self.current_meta, f, ensure_ascii=False, indent=2)
            except OSError as e:
                self.log.appendPlainText(f"条件の記録に失敗: {e}")
            self.img_times.append(sec)
            self.log.appendPlainText(f"完了（{fmt_time(sec)}）: {self.current_out}")
            self.show_image(self.current_out)
            self.add_history(self.current_out, top=True)
            self.done_count += 1
            self.consec_fail = 0
            self.next_slot()
            return
        if self.remaining <= 0 or self.user_stopped:
            return
        # ---- 失敗したとき ----
        self.log.appendPlainText(f"[失敗] {self.slot_label()} が失敗しました（終了コード {code}）")
        if not self.retry_used:
            self.retry_used = True
            self.status.setText(f"失敗したので、{RETRY_WAIT_SEC}秒待ってからやり直します…")
            self.log.appendPlainText(f"[やり直し] GPUが落ち着くまで {RETRY_WAIT_SEC}秒待ちます")
            QTimer.singleShot(RETRY_WAIT_SEC * 1000, self.retry_current)
            return
        self.failed_count += 1
        self.consec_fail += 1
        self.log.appendPlainText(f"[飛ばす] やり直しても失敗したので、{self.slot_label()} は飛ばします")
        if self.consec_fail >= MAX_CONSEC_FAIL:
            self.finish_batch(f"{MAX_CONSEC_FAIL}枚続けて失敗したので止めました（完成 {self.done_count}枚）。"
                              "パソコンを再起動してから試してください")
            return
        QTimer.singleShot(RETRY_WAIT_SEC * 1000, self.next_slot)

    def retry_current(self):
        if self.remaining > 0 and not self.user_stopped:
            self.run_one()

    def next_slot(self):
        if self.remaining <= 0 or self.user_stopped:
            return
        self.slot += 1
        self.retry_used = False
        if not self.is_endless and self.slot >= self.batch_total:
            extra = f"、失敗 {self.failed_count}枚" if self.failed_count else ""
            self.finish_batch(f"完了しました（{self.done_count}枚{extra}）")
            return
        self.pick_variation()
        self.run_one()

    def stop(self):
        self.remaining = 0
        self.user_stopped = True
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(3000)
        self.finish_batch(f"止めました（完成 {getattr(self, 'done_count', 0)}枚）")

    def update_progress(self):
        if not self.tick.isActive() or not hasattr(self, "slot"):
            return
        now = datetime.now()
        elapsed_img = (now - self.started_at).total_seconds()
        # 何も出力しないまま長い時間たったら、止まったとみなしてやり直す
        if (self.proc and self.proc.state() != QProcess.NotRunning
                and (now - self.last_output_at).total_seconds() > HANG_LIMIT_SEC):
            self.log.appendPlainText(f"[注意] {HANG_LIMIT_SEC // 60}分間反応がないので止めます")
            self.last_output_at = now
            self.proc.kill()
            return
        done = self.slot
        total = self.batch_total
        if self.phase == "sample" and self.step_total:
            frac = 0.1 + 0.85 * self.step_cur / self.step_total
            phase_txt = f"描いています {self.step_cur}/{self.step_total} ステップ"
        elif self.phase == "decode":
            frac = 0.97
            phase_txt = "仕上げ中（画像に変換しています）"
        else:
            frac = 0.03
            phase_txt = "モデルを読み込んでいます"
        if self.is_endless:
            self.progress.setValue(int(frac * 1000))
            self.progress.setFormat(f"{done + 1}枚目（止めるまで）　完成 {self.done_count}枚")
            total = done + 1
        else:
            overall = (done + frac) / total
            self.progress.setValue(int(overall * 1000))
            self.progress.setFormat(f"{done + 1}/{total} 枚目　{int(overall * 100)}%")

        # 残り時間の目安
        left_imgs = total - done - 1
        eta = None
        if self.img_times:
            avg = sum(self.img_times) / len(self.img_times)
            eta = max(avg - elapsed_img, 0) + avg * left_imgs
        elif self.phase in ("sample", "decode") and self.sec_per_it and self.step_total:
            before = (self.sampling_started_at - self.started_at).total_seconds()
            est_img = before + self.sec_per_it * self.step_total * 1.1 + 2
            eta = max(est_img - elapsed_img, 0) + est_img * left_imgs
        all_elapsed = (now - self.batch_started).total_seconds()
        txt = f"{phase_txt}　経過 {fmt_time(all_elapsed)}"
        if self.is_endless:
            if self.img_times:
                txt += f"　1枚 約{fmt_time(sum(self.img_times) / len(self.img_times))}"
        elif eta is not None:
            txt += f"　残り 約{fmt_time(eta)}"
        if self.failed_count:
            txt += f"　失敗 {self.failed_count}枚"
        self.eta.setText(txt)

    def notify(self, title, body):
        if not self.notify_done.isChecked():
            return
        if shutil.which("notify-send"):
            QProcess.startDetached("notify-send", ["-a", APP_NAME, "-i", "egakimado", title, body])
        sound = next((f for f in SOUND_FILES if os.path.isfile(f)), None)
        if sound:
            for player in ("pw-play", "paplay"):
                if shutil.which(player):
                    QProcess.startDetached(player, [sound])
                    break
        elif shutil.which("canberra-gtk-play"):
            QProcess.startDetached("canberra-gtk-play", ["-i", "complete"])

    def finish_batch(self, msg):
        self.status.setText(msg)
        self.gen_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        was_running = self.tick.isActive()
        self.tick.stop()
        if was_running and getattr(self, "batch_started", None):
            total_sec = (datetime.now() - self.batch_started).total_seconds()
            self.eta.setText(f"{msg}　かかった時間 {fmt_time(total_sec)}")
            if not self.is_endless and self.slot >= self.batch_total:
                self.progress.setValue(1000)
                self.progress.setFormat("完了")
            if self.queue_running:
                self.queue_job_finished(msg)
            elif not self.user_stopped:
                self.notify(APP_NAME, f"{msg}（{fmt_time(total_sec)}）")
                self.schedule_after_action()

    # ---------- 終わったらスリープ・シャットダウン ----------
    def schedule_after_action(self):
        action = self.after_done.currentData()
        if action not in ("suspend", "poweroff"):
            return
        word = "スリープ" if action == "suspend" else "シャットダウン"
        self.after_left = 60
        self.after_action = action
        self.after_box = QMessageBox(self)
        self.after_box.setWindowTitle(APP_NAME)
        self.after_box.setIcon(QMessageBox.Information)
        self.after_box.setStandardButtons(QMessageBox.Cancel)
        self.after_box.button(QMessageBox.Cancel).setText(f"{word}をやめる")
        self.after_box.setText(f"作り終わりました。{self.after_left}秒後にパソコンを{word}します。")
        self.after_box.rejected.connect(self.cancel_after_action)
        self.after_box.open()
        self.after_timer = QTimer(self)
        self.after_timer.setInterval(1000)
        self.after_timer.timeout.connect(lambda: self.after_tick(word))
        self.after_timer.start()
        self.log.appendPlainText(f"[終了後] 60秒後に{word}します")

    def after_tick(self, word):
        self.after_left -= 1
        if self.after_left > 0:
            self.after_box.setText(f"作り終わりました。{self.after_left}秒後にパソコンを{word}します。")
            return
        self.after_timer.stop()
        self.after_box.done(0)
        self.save_settings()
        self.log.appendPlainText(f"[終了後] {word}します")
        ok = QProcess.startDetached("systemctl", [self.after_action])
        if not ok:
            self.log.appendPlainText(f"[終了後] {word}できませんでした（systemctl が使えません）")
        self.after_done.setCurrentIndex(0)  # 次に起動したときに、またすぐ眠らないように

    def cancel_after_action(self, *_):
        t = getattr(self, "after_timer", None)
        if t and t.isActive():
            t.stop()
            self.log.appendPlainText("[終了後] スリープ・シャットダウンをやめました")
            self.status.setText("スリープ・シャットダウンをやめました")

    # ================= 表示・履歴・条件 =================
    @staticmethod
    def meta_path(png):
        return os.path.splitext(png)[0] + ".json"

    def read_meta(self, png):
        try:
            with open(self.meta_path(png), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def show_image(self, path):
        pix = QPixmap(path)
        if pix.isNull():
            return
        self.shown = path
        self.as_init_btn.setEnabled(True)
        self.del_btn.setEnabled(True)
        self.fav_btn.setEnabled(True)
        for b in (self.up_btn, self.wall_btn, self.kazari_btn):
            b.setEnabled(not self.upscaling())
        fav = self.is_fav(path)
        self.fav_btn.setChecked(fav)
        self.fav_btn.setText("★ お気に入り" if fav else "☆ お気に入り")
        self.preview.setPixmap(pix.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.preview.setToolTip(path)
        m = self.read_meta(path)
        if m:
            parts = []
            if m.get("japanese"):
                parts.append(f"日本語: {m['japanese']}")
            pr = m.get("prompt", "")
            parts.append(f"プロンプト: {pr[:120] + '…' if len(pr) > 120 else pr}")
            if m.get("style"):
                parts.append(f"画風: {m['style']}")
            if m.get("painter"):
                parts.append(f"画家風: {m['painter']}")
            if m.get("upscaled_from"):
                parts.append(f"2倍にした画像（元: {m['upscaled_from']}、{m.get('upscale_method', '')}）")
            if m.get("model"):
                parts.append(f"モデル: {os.path.splitext(m['model'])[0]}")
            parts.append(
                f"{m.get('width')}×{m.get('height')} / {m.get('steps')}ステップ / "
                f"CFG {m.get('cfg_scale')} / シード {m.get('seed')}"
            )
            self.info.setText("\n".join(parts))
            if m.get("lora"):
                self.info.setText(self.info.text() + f"\nLoRA: {m['lora']}（強さ {m.get('lora_weight')}）")
            if m.get("init_image"):
                self.info.setText(self.info.text() + f"\n元画像: {os.path.basename(m['init_image'])}（強さ {m.get('strength')}）")
            self.reuse_btn.setEnabled(True)
        else:
            self.info.setText(f"{os.path.basename(path)}（条件の記録なし）")
            self.reuse_btn.setEnabled(False)

    def reuse_conditions(self):
        m = self.read_meta(self.shown) if self.shown else None
        if not m:
            return
        model = m.get("model", "")
        if model:
            for j in range(self.model_combo.count()):
                if os.path.basename(self.model_combo.itemData(j) or "") == model:
                    self.model_combo.setCurrentIndex(j)
                    break
            else:
                self.log.appendPlainText(f"[注意] モデル {model} が一覧にないため、今のモデルのままです")
        self._applying_model = True
        self.set_kind(m.get("kind") or OLD_PRESET_TO_KIND.get(m.get("preset", ""), self.kind))
        if "quality_tags" in m:
            self.quality_tags.setChecked(bool(m["quality_tags"]))
        self.ja.setPlainText(m.get("japanese", ""))
        self.prompt.setPlainText(m.get("prompt", ""))
        self.neg.setPlainText(m.get("negative", ""))
        for b in self.style_buttons:
            b.setChecked(False)
        for i, (name, _) in enumerate(STYLES):
            if name == m.get("style"):
                self.style_buttons[i].setChecked(True)
        self.set_painter_by_name(m.get("painter", ""))
        size = f"{m.get('width')}x{m.get('height')}"
        if self.size.findText(size) < 0:
            self.size.addItem(size)
        self.size.setCurrentText(size)
        self.steps.setValue(int(m.get("steps", 4)))
        self.cfg.setValue(float(m.get("cfg_scale", 1.0)))
        self.seed_random.setChecked(False)
        self.seed.setValue(int(m.get("seed", 42)))
        self.count.setValue(1)
        self._applying_model = False
        if m.get("lora"):
            self.refresh_loras(keep=m["lora"])
            self.lora_weight.setValue(float(m.get("lora_weight", 0.8)))
            if m.get("lora_trigger"):
                self.lora_trigger.setText(m["lora_trigger"])
        else:
            self.lora.setCurrentIndex(0)
        init = m.get("init_image", "")
        if init and os.path.isfile(init):
            self.init_box.set_path(init)
            self.strength.setValue(float(m.get("strength", 0.6)))
        else:
            self.init_box.set_path("")
        self.status.setText("条件を戻しました（シード固定）。少しだけ変えて生成してみてください")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.shown:
            pix = QPixmap(self.shown)
            if not pix.isNull():
                self.preview.setPixmap(pix.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    HIST_PAGE = 300

    def add_history(self, path, top=False, refresh=True):
        item = QListWidgetItem(QIcon(make_thumb(path)), "★" if self.is_fav(path) else "")
        item.setData(Qt.UserRole, path)
        m = self.read_meta(path) or {}
        item.setData(Qt.UserRole + 1, m)
        item.setData(Qt.UserRole + 2, image_day(path, m))
        item.setToolTip(m.get("japanese") or m.get("prompt", "") or os.path.basename(path))
        if top:
            self.history.insertItem(0, item)
        else:
            self.history.addItem(item)
        if refresh:
            self.add_model_filter(m.get("model", ""))
            item.setHidden(not self.item_matches(item))
            self.update_hist_count()

    def load_history(self):
        self.history.clear()
        self.favs = self.load_favs()
        self.hist_all = scan_images(self.outdir.text())
        self.hist_loaded = 0
        self.load_more_history()

    def load_more_history(self):
        files = self.hist_all[self.hist_loaded:self.hist_loaded + self.HIST_PAGE]
        for pth in files:
            self.add_history(pth, refresh=False)
        self.hist_loaded += len(files)
        self.more_btn.setVisible(self.hist_loaded < len(self.hist_all))
        self.more_btn.setText(f"さらに読み込む（残り {len(self.hist_all) - self.hist_loaded}枚）")
        models = {self.history.item(i).data(Qt.UserRole + 1).get("model", "") for i in range(self.history.count())}
        for mname in sorted(x for x in models if x):
            self.add_model_filter(mname)
        self.apply_history_filter()

    def add_model_filter(self, model):
        if not model:
            return
        label = os.path.splitext(model)[0]
        if self.hist_model.findData(model) < 0:
            self.hist_model.addItem(label, model)

    def item_matches(self, it):
        path = it.data(Qt.UserRole)
        m = it.data(Qt.UserRole + 1) or {}
        if self.fav_only.isChecked() and not self.is_fav(path):
            return False
        model = self.hist_model.currentData()
        if model and m.get("model") != model:
            return False
        days = self.hist_date.currentData()
        if days is not None:
            since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
            if (it.data(Qt.UserRole + 2) or "") < since:
                return False
        q = self.hist_search.text().strip().lower()
        if q:
            text = " ".join(str(m.get(k, "")) for k in ("japanese", "prompt", "full_prompt", "model", "lora"))
            text += " " + os.path.basename(path)
            if not all(w in text.lower() for w in q.split()):
                return False
        return True

    # ---------- お気に入り ----------
    def favs_file(self):
        return os.path.join(self.outdir.text(), ".favorites.json")

    def load_favs(self):
        try:
            with open(self.favs_file(), encoding="utf-8") as f:
                return set(json.load(f))
        except (OSError, ValueError):
            return set()

    def save_favs(self):
        try:
            os.makedirs(self.outdir.text(), exist_ok=True)
            with open(self.favs_file(), "w", encoding="utf-8") as f:
                json.dump(sorted(self.favs), f, ensure_ascii=False, indent=1)
        except OSError as e:
            self.log.appendPlainText(f"お気に入りを保存できませんでした: {e}")

    def is_fav(self, path):
        if not hasattr(self, "favs"):
            self.favs = self.load_favs()
        return bool(path) and os.path.basename(path) in self.favs

    def toggle_fav(self, path, on=None):
        name = os.path.basename(path)
        on = (name not in self.favs) if on is None else on
        if on:
            self.favs.add(name)
        else:
            self.favs.discard(name)
        self.save_favs()
        for i in range(self.history.count()):
            it = self.history.item(i)
            if os.path.basename(it.data(Qt.UserRole)) == name:
                it.setText("★" if on else "")
        if path == self.shown:
            self.fav_btn.setChecked(on)
            self.fav_btn.setText("★ お気に入り" if on else "☆ お気に入り")
        self.apply_history_filter()

    def apply_history_filter(self, *_):
        if not hasattr(self, "hist_date"):
            return
        for i in range(self.history.count()):
            it = self.history.item(i)
            it.setHidden(not self.item_matches(it))
        self.update_hist_count()

    def update_hist_count(self):
        if not hasattr(self, "hist_count"):
            return
        n = self.history.count()
        shown = sum(1 for i in range(n) if not self.history.item(i).isHidden())
        favs = sum(1 for i in range(n) if self.is_fav(self.history.item(i).data(Qt.UserRole)))
        head = f"{shown}/{n}枚表示" if shown != n else f"{n}枚"
        self.hist_count.setText(f"{head}（★{favs}）　右クリックでメニュー")

    # ---------- 削除・比較 ----------
    def selected_paths(self):
        return [it.data(Qt.UserRole) for it in self.history.selectedItems() if not it.isHidden()]

    def on_history_selection(self):
        self.compare_btn.setEnabled(len(self.selected_paths()) == 2)

    def delete_images(self, paths):
        paths = [p for p in paths if p]
        if not paths:
            return
        msg = (f"「{os.path.basename(paths[0])}」をゴミ箱へ移しますか？" if len(paths) == 1
               else f"{len(paths)}枚の画像をゴミ箱へ移しますか？")
        if QMessageBox.question(self, "削除の確認", msg + "\n（ゴミ箱から元に戻せます）") != QMessageBox.Yes:
            return
        failed = []
        for path in paths:
            ok = QFile.moveToTrash(path)
            if not ok and os.path.exists(path):
                failed.append(path)
                continue
            meta = self.meta_path(path)
            if os.path.exists(meta):
                QFile.moveToTrash(meta)
            self.favs.discard(os.path.basename(path))
            for i in range(self.history.count() - 1, -1, -1):
                if self.history.item(i).data(Qt.UserRole) == path:
                    self.history.takeItem(i)
            if path == self.shown:
                self.shown = None
                self.preview.setPixmap(QPixmap())
                self.preview.setText("ここに画像が表示されます")
                self.info.setText("")
                for b in (self.reuse_btn, self.as_init_btn, self.fav_btn, self.del_btn,
                          self.up_btn, self.wall_btn, self.kazari_btn):
                    b.setEnabled(False)
        self.save_favs()
        self.update_hist_count()
        if failed:
            QMessageBox.warning(self, "削除", "ゴミ箱へ移せなかった画像があります:\n" + "\n".join(failed))
        else:
            self.status.setText(f"{len(paths)}枚をゴミ箱へ移しました")

    def info_text(self, path):
        m = self.read_meta(path)
        if not m:
            return os.path.basename(path)
        lines = [os.path.basename(path)]
        if m.get("model"):
            lines.append(f"モデル: {os.path.splitext(m['model'])[0]}")
        pr = m.get("prompt", "")
        lines.append(f"プロンプト: {pr[:150] + '…' if len(pr) > 150 else pr}")
        lines.append(f"{m.get('width')}×{m.get('height')} / {m.get('steps')}ステップ / "
                     f"CFG {m.get('cfg_scale')} / シード {m.get('seed')}"
                     + (f" / {fmt_time(m['seconds'])}" if m.get("seconds") else ""))
        if m.get("lora"):
            lines.append(f"LoRA: {m['lora']}（強さ {m.get('lora_weight')}）")
        return "\n".join(lines)

    def compare_selected(self):
        paths = self.selected_paths()
        if len(paths) != 2:
            QMessageBox.information(self, "比べる", "Ctrl キーを押しながら、履歴の画像を2枚選んでください。")
            return
        dlg = CompareDialog(self, paths, [self.info_text(p) for p in paths])
        dlg.show()

    def history_menu(self, pos):
        it = self.history.itemAt(pos)
        if it is None:
            return
        if not it.isSelected():
            self.history.clearSelection()
            it.setSelected(True)
        path = it.data(Qt.UserRole)
        sel = self.selected_paths()
        menu = QMenu(self)
        fav = self.is_fav(path)
        a_fav = menu.addAction("☆ お気に入りから外す" if fav else "★ お気に入りにする")
        a_show = menu.addAction("大きく表示")
        a_reuse = menu.addAction("↩ この画像の条件を入力欄に戻す")
        a_init = menu.addAction("🖼 この画像を元にする")
        a_cmp = menu.addAction("⇔ 選んだ2枚を比べる")
        a_cmp.setEnabled(len(sel) == 2)
        a_review = menu.addAction("🌅 ここから見返す")
        a_copy = menu.addAction("★の画像をまとめてフォルダにコピー…")
        menu.addSeparator()
        a_up = menu.addAction("🔍 2倍にする")
        a_up.setEnabled(not self.upscaling())
        a_wall = menu.addAction("🖥 壁紙にする")
        a_kazari = menu.addAction("🎨 かざり窓で背景にする")
        a_tsumugi = menu.addAction(f"🎞 選んだ{len(sel)}枚をつむぎ窓へ" if len(sel) > 1 else "🎞 ★の画像をつむぎ窓へ")
        menu.addSeparator()
        a_del = menu.addAction(f"🗑 削除（{len(sel)}枚）" if len(sel) > 1 else "🗑 削除")
        act = menu.exec(self.history.viewport().mapToGlobal(pos))
        if act == a_fav:
            for p in (sel or [path]):
                self.toggle_fav(p, on=not fav)
        elif act == a_show:
            self.show_image(path)
        elif act == a_reuse:
            self.show_image(path)
            self.reuse_conditions()
        elif act == a_init:
            self.init_box.set_path(path)
        elif act == a_cmp:
            self.compare_selected()
        elif act == a_review:
            dlg = ReviewDialog(self, None)
            if path in dlg.paths:
                dlg.idx = dlg.paths.index(path)
                dlg.show_current()
            dlg.show()
        elif act == a_copy:
            self.copy_favorites()
        elif act == a_up:
            self.upscale_image(path)
        elif act == a_wall:
            self.set_wallpaper(path)
        elif act == a_kazari:
            self.send_to_kazari(path)
        elif act == a_tsumugi:
            self.send_to_tsumugi(sel if len(sel) > 1 else None)
        elif act == a_del:
            self.delete_images(sel or [path])

    # ---------- 見返し ----------
    def collect_images(self, period):
        paths = scan_images(self.outdir.text())[:3000]
        if period is None:
            return paths
        if period == "fav":
            return [p for p in paths if self.is_fav(p)]
        metas = {p: (self.read_meta(p) or {}) for p in paths}
        if period == "batch":
            last = next((metas[p].get("batch_id") for p in paths if metas[p].get("batch_id")), None)
            if last:
                return [p for p in paths if metas[p].get("batch_id") == last]
            period = 0  # 古い画像しかないときは「今日」
        since = (datetime.now() - timedelta(days=period)).strftime("%Y-%m-%d")
        return [p for p in paths if image_day(p, metas[p]) >= since]

    def open_review(self, period="batch"):
        dlg = ReviewDialog(self, period)
        dlg.show()
        dlg.setFocus()

    def copy_favorites(self, paths=None):
        if paths is None:
            paths = [p for p in scan_images(self.outdir.text()) if self.is_fav(p)]
        if not paths:
            QMessageBox.information(self, "★をコピー", "★を付けた画像がありません。")
            return
        dest = QFileDialog.getExistingDirectory(self, f"★の画像 {len(paths)}枚のコピー先を選ぶ",
                                                os.path.join(HOME, "Pictures"))
        if not dest:
            return
        copied = skipped = 0
        for pth in paths:
            target = os.path.join(dest, os.path.basename(pth))
            if os.path.exists(target):
                skipped += 1
                continue
            try:
                shutil.copy2(pth, target)
                copied += 1
            except OSError as e:
                self.log.appendPlainText(f"コピーできませんでした: {pth} ({e})")
        msg = f"{copied}枚をコピーしました"
        if skipped:
            msg += f"（同じ名前があった {skipped}枚は飛ばしました）"
        QMessageBox.information(self, "★をコピー", f"{msg}\n{dest}")

    # ---------- 壁紙・ほかの窓へ送る ----------
    def upscaling(self):
        return bool(getattr(self, "up_proc", None)) and self.up_proc.state() != QProcess.NotRunning

    # ---------- 2倍にする ----------
    def upscale_model_path(self):
        return self.up_model.text() or os.path.join(self.models_dir.text(), UPSCALE_MODEL_REL)

    def show_upscale_caps(self):
        caps = sd_cli_caps(self.sd_cli.text())
        model_ok = os.path.isfile(self.upscale_model_path())
        if not caps["help"]:
            txt = "sd-cli の説明を読めませんでした（場所を確かめてください）"
        elif caps["upscale_mode"] and caps["upscale_model"]:
            txt = "✅ この sd-cli は拡大専用のAIに対応しています。"
            txt += "　✅ 拡大モデルもあります" if model_ok else "　❌ 拡大モデルがありません（はじめての準備でダウンロードできます）"
        else:
            txt = ("❌ この sd-cli は、できあがった画像だけを拡大する機能に対応していないようです。"
                   "「AIで描き込みながら拡大」を使います（はじめての準備で sd-cli を最新版に作り直すと使えるかもしれません）")
        if caps["vae_tiling"]:
            txt += "\n大きな画像は少しずつ処理する設定（--vae-tiling）で作ります"
        self.up_caps.setText(txt)
        return caps

    def upscale_image(self, path, force_ai=False):
        if not path or not os.path.isfile(path) or self.upscaling():
            return
        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.information(self, "2倍にする", "いま生成中です。終わってから使ってください。")
            return
        cli = self.sd_cli.text()
        if not os.path.isfile(cli):
            QMessageBox.warning(self, "2倍にする", "sd-cli が見つかりません。設定タブで指定してください。")
            return
        caps = sd_cli_caps(cli)
        up_model = self.upscale_model_path()
        esrgan_ok = caps["upscale_mode"] and caps["upscale_model"] and os.path.isfile(up_model)
        method = self.up_method.currentData()
        if method == "esrgan" and not esrgan_ok:
            why = ("拡大モデルがありません。設定タブの「はじめての準備」でダウンロードできます。"
                   if caps["upscale_mode"] else
                   "この sd-cli は拡大専用のAIに対応していないようです。")
            QMessageBox.information(self, "2倍にする", why + "\n設定タブの「2倍にする方法」を「おまかせ」にすると、AI描き込みで2倍にします。")
            return
        use_esrgan = esrgan_ok and method != "ai" and not force_ai

        img = QImage(path)
        if img.isNull():
            return
        w0, h0 = img.width(), img.height()
        tw, th = w0 * 2, h0 * 2
        base = os.path.splitext(path)[0]
        out = base + "_x2.png"
        n = 2
        while os.path.exists(out):
            out = f"{base}_x2_{n}.png"
            n += 1
        meta = self.read_meta(path) or {}
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        in_dir = os.path.join(self.outdir.text(), ".inputs")
        os.makedirs(in_dir, exist_ok=True)

        if use_esrgan:
            tmp = os.path.join(in_dir, f"up_{stamp}_x4.png")
            args = ["-M", "upscale", "-i", path, "--upscale-model", up_model, "-o", tmp]
            method_txt = "拡大専用のAI（ESRGAN）"
        else:
            tw, th = (tw // 64) * 64 or 64, (th // 64) * 64 or 64
            if max(tw, th) > 2048 and QMessageBox.question(
                    self, "2倍にする",
                    f"{tw}×{th} ととても大きくなります。内蔵GPUだと時間がかかり、"
                    "途中で止まることもあります。続けますか？") != QMessageBox.Yes:
                return
            model = self.model_path()
            if meta.get("model"):
                for j in range(self.model_combo.count()):
                    if os.path.basename(self.model_combo.itemData(j) or "") == meta["model"]:
                        model = self.model_combo.itemData(j)
                        break
            if not os.path.isfile(model):
                QMessageBox.warning(self, "2倍にする", "モデルが見つかりません。")
                return
            src = os.path.join(in_dir, f"up_{stamp}_input.png")
            img.scaled(tw, th, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(
                QImage.Format_RGB888).save(src, "PNG")
            # 条件の記録がない画像は、絵の中身を変えないよう当たりさわりのない言葉だけにする
            prompt = meta.get("full_prompt") or "high quality, detailed, sharp focus"
            neg = meta.get("full_negative", "")
            steps = int(meta.get("steps") or self.steps.value())
            steps = max(steps, math.ceil(4 / UPSCALE_STRENGTH))
            cfg = float(meta.get("cfg_scale") or self.cfg.value())
            seed = int(meta.get("seed", random.randint(0, 2_147_483_647)))
            tmp = out
            args = ["-m", model, "-p", prompt, "-W", str(tw), "-H", str(th), "--steps", str(steps),
                    "--cfg-scale", f"{cfg}", "-s", str(seed), "-i", src,
                    "--strength", f"{UPSCALE_STRENGTH:.2f}", "-o", tmp]
            if neg:
                args += ["-n", neg]
            if "<lora:" in prompt:
                args += ["--lora-model-dir", self.lora_dir.text()]
            if caps["vae_tiling"]:
                args.append("--vae-tiling")
            method_txt = "AI描き込み"

        self.up_job = {"src": path, "out": out, "tmp": tmp, "w": w0 * 2, "h": h0 * 2,
                       "meta": meta, "method": method_txt, "started": datetime.now(),
                       "esrgan": use_esrgan}
        self.log.appendPlainText(f"\n===== 2倍にする（{method_txt}）: {os.path.basename(path)} =====")
        self.status.setText(f"2倍にしています（{method_txt}）…")
        self.gen_btn.setEnabled(False)
        for b in (self.up_btn,):
            b.setEnabled(False)
        self.up_proc = QProcess(self)
        self.up_proc.setProcessChannelMode(QProcess.MergedChannels)
        self.up_proc.readyReadStandardOutput.connect(self.on_up_output)
        self.up_proc.finished.connect(self.on_up_finished)
        self.up_proc.errorOccurred.connect(
            lambda e: self.on_up_finished(-1, None) if e == QProcess.FailedToStart else None)
        self.up_proc.start(cli, args)

    def on_up_output(self):
        data = bytes(self.up_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        data = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", data)
        for line in data.replace("\r", "\n").splitlines():
            if not line.strip():
                continue
            m = STEP_RE.search(line)
            if m:
                self.status.setText(f"2倍にしています（{self.up_job['method']}） {m.group(1)}/{m.group(2)}")
                if int(m.group(1)) < int(m.group(2)):
                    continue
            self.log.appendPlainText(line)

    def on_up_finished(self, code, _status=None):
        job = getattr(self, "up_job", None)
        self.gen_btn.setEnabled(True)
        if not job:
            return
        self.up_job = None
        ok = code == 0 and os.path.isfile(job["tmp"])
        if ok and job["tmp"] != job["out"]:
            # 拡大専用のAIは4倍で出てくるので、2倍に縮めて仕上げる
            big = QImage(job["tmp"])
            ok = not big.isNull() and big.scaled(job["w"], job["h"], Qt.IgnoreAspectRatio,
                                                 Qt.SmoothTransformation).save(job["out"], "PNG")
            try:
                os.remove(job["tmp"])
            except OSError:
                pass
        sec = (datetime.now() - job["started"]).total_seconds()
        if not ok and job.get("esrgan") and self.up_method.currentData() == "auto":
            self.log.appendPlainText("[2倍] 拡大専用のAIでうまくいかなかったので、AI描き込みでやり直します")
            QTimer.singleShot(3000, lambda: self.upscale_image(job["src"], force_ai=True))
            return
        if not ok:
            self.status.setText("2倍にできませんでした。ログを確認してください")
            self.log.appendPlainText(f"[2倍] 失敗しました（終了コード {code}）")
            if self.shown:
                self.up_btn.setEnabled(True)
            return
        meta = dict(job["meta"])
        res = QImage(job["out"])
        meta.update({"width": res.width(), "height": res.height(),
                     "upscaled_from": os.path.basename(job["src"]),
                     "upscale_method": job["method"],
                     "created": datetime.now().isoformat(timespec="seconds"),
                     "seconds": round(sec, 1)})
        try:
            with open(self.meta_path(job["out"]), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        except OSError:
            pass
        self.add_history(job["out"], top=True)
        self.show_image(job["out"])
        self.status.setText(f"2倍にしました（{res.width()}×{res.height()}、{fmt_time(sec)}）")
        self.log.appendPlainText(f"[2倍] できました: {job['out']}")

    def set_wallpaper(self, path):
        if not path or not os.path.isfile(path):
            return
        if not shutil.which("gsettings"):
            QMessageBox.information(self, "壁紙", "gsettings が見つからないため、壁紙を変えられませんでした。")
            return
        # 履歴から消しても壁紙が消えないよう、壁紙用のフォルダにコピーしてから使う
        bg_dir = os.path.join(HOME, ".local", "share", "backgrounds")
        os.makedirs(bg_dir, exist_ok=True)
        dest = os.path.join(bg_dir, "egakimado_" + os.path.basename(path))
        try:
            shutil.copy2(path, dest)
        except OSError as e:
            QMessageBox.warning(self, "壁紙", f"コピーできませんでした: {e}")
            return
        uri = QUrl.fromLocalFile(dest).toString()
        for key, val in (("picture-uri", uri), ("picture-uri-dark", uri), ("picture-options", "zoom")):
            QProcess.execute("gsettings", ["set", "org.gnome.desktop.background", key, val])
        self.status.setText("壁紙にしました")
        self.log.appendPlainText(f"[壁紙] {dest}")

    def find_mado(self, cmd, name, repo):
        exe = shutil.which(cmd)
        if not exe:
            QMessageBox.information(
                self, name, f"{name}が見つかりませんでした。\n"
                f"https://github.com/kenjiiida-commits/{repo} から入れてください。")
        return exe

    def send_to_kazari(self, path):
        if not path or not os.path.isfile(path):
            return
        exe = self.find_mado("kazari-mado", "かざり窓", "KazariMado")
        if exe:
            QProcess.startDetached(exe, ["--background", path])
            self.status.setText("かざり窓に背景として送りました")

    def send_to_tsumugi(self, paths=None):
        if paths is None:
            sel = self.selected_paths()
            if len(sel) > 1:
                paths = sel
            else:
                paths = [p for p in scan_images(self.outdir.text()) if self.is_fav(p)]
                if paths and QMessageBox.question(
                        self, "つむぎ窓へ", f"★を付けた画像 {len(paths)}枚を、つむぎ窓に送りますか？\n"
                        "（履歴で Ctrl を押しながら選ぶと、選んだ画像だけを送れます）") != QMessageBox.Yes:
                    return
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            QMessageBox.information(self, "つむぎ窓へ", "送る画像がありません。★を付けるか、履歴で2枚以上選んでください。")
            return
        exe = self.find_mado("tsumugi-mado", "つむぎ窓", "TsumugiMado")
        if not exe:
            return
        paths = sorted(paths, key=lambda p: os.path.getmtime(p))  # 作った順に並べる
        QProcess.startDetached(exe, paths)
        self.status.setText(f"つむぎ窓に {len(paths)}枚を送りました")

    def open_folder(self):
        d = self.outdir.text()
        os.makedirs(d, exist_ok=True)
        QProcess.startDetached("xdg-open", [d])


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("egakimado")
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName("egakimado")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
