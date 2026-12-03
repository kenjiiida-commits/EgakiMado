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
import os
import random
import re
import shutil
import sys
from datetime import datetime

from PySide6.QtCore import QByteArray, QFile, QProcess, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
    QFileDialog, QFormLayout, QInputDialog, QMenu, QScrollArea, QToolButton,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter,
    QTabWidget, QVBoxLayout, QWidget,
)

APP_NAME = "えがき窓"
APP_VERSION = "1.4.0"
HOME = os.path.expanduser("~")
DEFAULT_SD_CLI = os.path.join(HOME, "stable-diffusion.cpp/build/bin/sd-cli")
DEFAULT_MODELS_DIR = os.path.join(HOME, "sd-models")
MODEL_EXT = (".safetensors", ".gguf", ".ckpt")
DEFAULT_OUT = os.path.join(HOME, "Pictures/sd-output")
DEFAULT_LMS_URL = "http://localhost:1234"
DEFAULT_LORA_DIR = os.path.join(HOME, "sd-models/lora")
DEFAULT_LMS_CLI = os.path.join(HOME, ".lmstudio/bin/lms")

SIZES = [
    "512x512", "512x768", "768x512", "768x768",
    "1024x1024", "832x1216", "1216x832", "896x1152", "1152x896",
]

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
LIMITS = {False: (14, 50), True: (22, 60)}  # (最大フレーズ数, 最大単語数)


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
        tabs.addTab(self.build_settings_tab(), "設定")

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
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFixedHeight(130)
        cl.addWidget(self.preview, 1)
        cl.addWidget(self.info)
        cl.addLayout(row)
        cl.addLayout(row2)
        cl.addWidget(QLabel("ログ"))
        cl.addWidget(self.log)

        # ---------- 右側：履歴 ----------
        self.history = QListWidget()
        self.history.setViewMode(QListWidget.IconMode)
        self.history.setIconSize(QSize(140, 140))
        self.history.setResizeMode(QListWidget.Adjust)
        self.history.setMinimumWidth(180)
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
        htool = QHBoxLayout()
        self.fav_only = QPushButton("★だけ")
        self.fav_only.setCheckable(True)
        self.fav_only.setToolTip("お気に入りだけを表示します")
        self.fav_only.toggled.connect(self.apply_history_filter)
        self.compare_btn = QPushButton("⇔ 比べる")
        self.compare_btn.setEnabled(False)
        self.compare_btn.setToolTip("Ctrl キーを押しながら2枚クリックして選び、押してください")
        self.compare_btn.clicked.connect(self.compare_selected)
        htool.addWidget(self.fav_only)
        htool.addWidget(self.compare_btn)
        self.hist_count = QLabel("")
        self.hist_count.setStyleSheet("color:#888; font-size:11px;")
        hl.addLayout(htool)
        hl.addWidget(self.history, 1)
        hl.addWidget(self.hist_count)

        split = QSplitter()
        split.addWidget(tabs)
        split.addWidget(center)
        split.addWidget(hist_box)
        split.setSizes([460, 600, 190])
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

        self.size = QComboBox()
        self.size.addItems(SIZES)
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
        form.addRow("サイズ", self.size)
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

    def build_settings_tab(self):
        w = QWidget()
        form = QFormLayout(w)
        self.sd_cli = PathRow(DEFAULT_SD_CLI)
        self.models_dir = PathRow(DEFAULT_MODELS_DIR, pick_dir=True)
        self.models_dir.edit.editingFinished.connect(lambda: self.refresh_models())
        self.outdir = PathRow(DEFAULT_OUT, pick_dir=True)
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
            "size": self.size.currentText(),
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
        cw, ch = map(int, self.size.currentText().split("x"))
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

    def full_prompt(self, extra_words=None, style_idx=None):
        p = self.prompt.toPlainText().strip()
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
        self.prompt.setPlainText(text)
        self.status.setText("英語に変換しました")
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
        self.endless.setChecked(s.value("endless", "false") == "true")
        self.vary.setChecked(s.value("vary", "false") == "true")
        self.vary_style.setChecked(s.value("vary_style", "false") == "true")
        # スリープ・シャットダウンは毎回選び直す（うっかり防止のため保存しない）
        self.lms_cli.edit.setText(s.value("lms_cli", DEFAULT_LMS_CLI))
        self.lora_dir.edit.setText(s.value("lora_dir", DEFAULT_LORA_DIR))
        self.lora_weight.setValue(float(s.value("lora_weight", 0.8)))
        self.refresh_loras(keep=s.value("lora", ""))
        self.refresh_templates()
        self.migrate_old_presets()
        self.refresh_models(keep=s.value("model_file", ""))

    def save_settings(self):
        s = self.settings
        s.setValue("ja", self.ja.toPlainText())
        s.setValue("prompt", self.prompt.toPlainText())
        s.setValue("neg", self.neg.toPlainText())
        s.setValue("style", self.current_style())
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
        self.img_times = []
        self.pick_variation()
        self.tick.start()
        self.gen_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.run_one()

    def pick_variation(self):
        """おまかせバリエーション：この1枚に足す言葉と画風を決める（やり直しのときは同じものを使う）"""
        self.slot_words, self.slot_word_labels, self.slot_style = [], [], None
        if not self.vary.isChecked():
            return
        for title, words in random.sample(PROMPT_HELPERS, 2):
            ja, en = random.choice(words)
            self.slot_words.append(en)
            self.slot_word_labels.append(ja)
        if self.vary_style.isChecked() and self.current_style() < 0:
            self.slot_style = random.randrange(len(STYLES))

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
        w, h = self.size.currentText().split("x")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.current_out = os.path.join(self.outdir.text(), f"{stamp}_s{seed}.png")
        full = self.full_prompt(extra_words=self.slot_words, style_idx=self.slot_style)
        neg = self.full_negative()
        st = self.current_style() if self.slot_style is None else self.slot_style
        self.current_meta = {
            "japanese": self.ja.toPlainText().strip(),
            "prompt": self.prompt.toPlainText().strip(),
            "style": STYLES[st][0] if st >= 0 else "",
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
        if self.slot_word_labels or self.slot_style is not None:
            vs = "・".join(self.slot_word_labels + ([STYLES[self.slot_style][0]] if self.slot_style is not None else []))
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
            if not self.user_stopped:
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

    def add_history(self, path, top=False):
        icon = QIcon(QPixmap(path).scaled(140, 140, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        item = QListWidgetItem(icon, "★" if self.is_fav(path) else "")
        item.setData(Qt.UserRole, path)
        m = self.read_meta(path)
        item.setToolTip(m.get("japanese") or m.get("prompt", "") if m else os.path.basename(path))
        if top:
            self.history.insertItem(0, item)
        else:
            self.history.addItem(item)
        if self.fav_only.isChecked() and not self.is_fav(path):
            item.setHidden(True)
        self.update_hist_count()

    def load_history(self):
        d = self.outdir.text()
        if not os.path.isdir(d):
            return
        self.favs = self.load_favs()
        files = sorted((f for f in os.listdir(d) if f.lower().endswith(".png")), reverse=True)[:200]
        for f in files:
            self.add_history(os.path.join(d, f))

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
        only = self.fav_only.isChecked()
        for i in range(self.history.count()):
            it = self.history.item(i)
            it.setHidden(only and not self.is_fav(it.data(Qt.UserRole)))
        self.update_hist_count()

    def update_hist_count(self):
        if not hasattr(self, "hist_count"):
            return
        n = self.history.count()
        favs = sum(1 for i in range(n) if self.is_fav(self.history.item(i).data(Qt.UserRole)))
        self.hist_count.setText(f"{n}枚（★{favs}）　右クリックでメニュー")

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
                for b in (self.reuse_btn, self.as_init_btn, self.fav_btn, self.del_btn):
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
        elif act == a_del:
            self.delete_images(sel or [path])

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
