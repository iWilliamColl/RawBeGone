"""字幕文本的语言与简繁判定。

本模块不依赖 MoviePilot 宿主，可离线测试。判定思路：

1. 按行拆分文本，含假名的行视为日文、含谚文的行视为韩文，其余含汉字的行作为中文候选；
2. 中文候选行中统计成对的「简体特征字」与「繁体特征字」命中数，按比例判定简体、繁体或简繁双语；
3. 有效汉字过少时返回 insufficient，交由上层决定是否复核。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 判定结果
ZH_HANS = "zh-hans"
ZH_HANT = "zh-hant"
ZH_MIXED = "zh-mixed"
NON_CHINESE = "non-chinese"
INSUFFICIENT = "insufficient"

# 中文候选行至少需要的汉字数量
MIN_HANZI = 30
# 简繁特征字命中总数下限，低于该值视为无法判断
MIN_MARKERS = 4
# 简繁双语时每一侧至少需要的命中数
MIN_SIDE_MARKERS = 5
# 简体占比阈值：高于 HANS_RATIO 判简体，低于 HANT_RATIO 判繁体，介于两者之间且两侧都显著时判双语
HANS_RATIO = 0.8
HANT_RATIO = 0.2
# 含假名/谚文的行与日文/韩文共存时，中文行至少占全部有效行的比例（用于排除纯日文字幕中零星的纯汉字行）
MIN_ZH_LINE_SHARE = 0.3
# 拉丁字母达到该数量且汉字不足时，可确认是非中文字幕
MIN_LATIN_FOR_NON_CHINESE = 200
# 假名/谚文达到该数量且汉字不足时，可确认是非中文字幕
MIN_KANA_FOR_NON_CHINESE = 40

# 简体字 → 繁体字（含常见异体）。只收录两侧字形不同、且在对方字形体系中极少出现的常用字。
_PAIRS: tuple[tuple[str, str], ...] = (
    ("们", "們"), ("这", "這"), ("说", "說説"), ("来", "來"), ("时", "時"),
    ("为", "為爲"), ("会", "會"), ("没", "沒"), ("对", "對"), ("还", "還"),
    ("发", "發髮"), ("过", "過"), ("后", "後"), ("里", "裡裏"), ("现", "現"),
    ("开", "開"), ("关", "關"), ("问", "問"), ("么", "麼"), ("听", "聽"),
    ("让", "讓"), ("谁", "誰"), ("样", "樣"), ("头", "頭"), ("东", "東"),
    ("见", "見"), ("进", "進"), ("长", "長"), ("话", "話"), ("门", "門"),
    ("车", "車"), ("机", "機"), ("电", "電"), ("动", "動"), ("点", "點"),
    ("经", "經"), ("实", "實"), ("当", "當"), ("学", "學"), ("国", "國"),
    ("气", "氣"), ("业", "業"), ("应", "應"), ("爱", "愛"), ("觉", "覺"),
    ("边", "邊"), ("个", "個"), ("吗", "嗎"), ("从", "從"), ("给", "給"),
    ("认", "認"), ("识", "識"), ("谢", "謝"), ("请", "請"), ("买", "買"),
    ("卖", "賣"), ("钱", "錢"), ("马", "馬"), ("鸟", "鳥"), ("鱼", "魚"),
    ("龙", "龍"), ("书", "書"), ("写", "寫"), ("读", "讀"), ("词", "詞"),
    ("语", "語"), ("讲", "講"), ("记", "記"), ("计", "計"), ("论", "論"),
    ("设", "設"), ("许", "許"), ("试", "試"), ("该", "該"), ("证", "證"),
    ("诉", "訴"), ("谈", "談"), ("调", "調"), ("变", "變"), ("难", "難"),
    ("欢", "歡"), ("观", "觀"), ("视", "視"), ("亲", "親"), ("热", "熱"),
    ("两", "兩"), ("乐", "樂"), ("华", "華"), ("号", "號"), ("员", "員"),
    ("团", "團"), ("图", "圖"), ("场", "場"), ("坏", "壞"), ("处", "處"),
    ("备", "備"), ("妈", "媽"), ("宝", "寶"), ("导", "導"), ("将", "將"),
    ("尔", "爾"), ("层", "層"), ("岁", "歲"), ("带", "帶"), ("师", "師"),
    ("帮", "幫"), ("广", "廣"), ("张", "張"), ("强", "強"), ("归", "歸"),
    ("怀", "懷"), ("态", "態"), ("总", "總"), ("恶", "惡"), ("惊", "驚"),
    ("战", "戰"), ("担", "擔"), ("换", "換"), ("显", "顯"), ("杀", "殺"),
    ("极", "極"), ("枪", "槍"), ("梦", "夢"), ("检", "檢"), ("楼", "樓"),
    ("毕", "畢"), ("汉", "漢"), ("灭", "滅"), ("灯", "燈"), ("灵", "靈"),
    ("烟", "煙"), ("爷", "爺"), ("独", "獨"), ("猪", "豬"), ("猫", "貓"),
    ("环", "環"), ("画", "畫"), ("尽", "盡"), ("确", "確"), ("种", "種"),
    ("称", "稱"), ("笔", "筆"), ("简", "簡"), ("类", "類"), ("红", "紅"),
    ("级", "級"), ("线", "線綫"), ("练", "練"), ("组", "組"), ("细", "細"),
    ("终", "終"), ("结", "結"), ("绝", "絕"), ("继", "繼"), ("续", "續"),
    ("网", "網"), ("职", "職"), ("脑", "腦"), ("脸", "臉"), ("节", "節"),
    ("药", "藥"), ("获", "獲"), ("虽", "雖"), ("装", "裝"), ("讨", "討"),
    ("训", "訓"), ("评", "評"), ("误", "誤"), ("负", "負"), ("责", "責"),
    ("败", "敗"), ("质", "質"), ("贵", "貴"), ("费", "費"), ("赶", "趕"),
    ("轻", "輕"), ("输", "輸"), ("运", "運"), ("远", "遠"), ("连", "連"),
    ("选", "選"), ("适", "適"), ("钟", "鐘鍾"), ("铁", "鐵"), ("银", "銀"),
    ("错", "錯"), ("闭", "閉"), ("间", "間"), ("队", "隊"), ("阳", "陽"),
    ("险", "險"), ("随", "隨"), ("须", "須"), ("顺", "順"), ("顾", "顧"),
    ("领", "領"), ("题", "題"), ("风", "風"), ("飞", "飛"), ("饭", "飯"),
    ("馆", "館"), ("鸡", "雞"), ("万", "萬"), ("与", "與"), ("专", "專"),
    ("严", "嚴"), ("举", "舉"), ("义", "義"), ("乱", "亂"), ("争", "爭"),
    ("产", "產産"), ("仅", "僅"), ("价", "價"), ("众", "眾衆"), ("传", "傳"),
    ("伤", "傷"), ("体", "體"), ("儿", "兒"), ("兴", "興"), ("养", "養"),
    ("军", "軍"), ("农", "農"), ("别", "別"), ("刚", "剛"), ("剧", "劇"),
    ("办", "辦"), ("务", "務"), ("劳", "勞"), ("区", "區"), ("医", "醫"),
    ("单", "單"), ("卫", "衛"), ("却", "卻"), ("历", "歷曆"), ("压", "壓"),
    ("双", "雙"), ("响", "響"), ("园", "園"), ("圆", "圓"), ("圣", "聖"),
    ("够", "夠"), ("奋", "奮"), ("妇", "婦"), ("宁", "寧"), ("审", "審"),
    ("宽", "寬"), ("寻", "尋"), ("属", "屬"), ("岛", "島"), ("庆", "慶"),
    ("废", "廢"), ("异", "異"), ("弃", "棄"), ("弹", "彈"), ("录", "錄"),
    ("忆", "憶"), ("怜", "憐"), ("恋", "戀"), ("惯", "慣"), ("内", "內"),
    ("执", "執"), ("护", "護"), ("报", "報"), ("拥", "擁"), ("挥", "揮"), ("损", "損"), ("摄", "攝"),
    ("敌", "敵"), ("数", "數"), ("断", "斷"), ("无", "無"), ("旧", "舊"),
    ("权", "權"), ("条", "條"), ("杂", "雜"), ("标", "標"),
    ("树", "樹"), ("桥", "橋"), ("欧", "歐"),
    ("决", "決"), ("况", "況"), ("净", "淨"), ("温", "溫"), ("满", "滿"),
    ("测", "測"), ("济", "濟"), ("灾", "災"), ("烦", "煩"),
)

# 简体特征字集合与繁体特征字集合
SIMP_CHARS: frozenset[str] = frozenset(s for s, t in _PAIRS if s not in t)
TRAD_CHARS: frozenset[str] = frozenset(c for s, t in _PAIRS if s not in t for c in t)

# 简繁两种字形里都很常见、且字形相同的高频汉字，用于在 GB18030 与 Big5 解码结果之间择优
_COMMON_SHARED = (
    "的一是不了人我在有他中大上你到就要也好她和那得着看自己想去都可以知道"
    "什事情出生年子小心多么天下手家地方明白日月里面前后又再把被很真正太好吧呢啊"
)
COMMON_HANZI: frozenset[str] = frozenset(_COMMON_SHARED) | SIMP_CHARS | TRAD_CHARS

# 语言标签集合（参考官方 AutoSubtitle 插件）
SIMP_TAGS: frozenset[str] = frozenset({
    "zh-cn", "zh_cn", "zh-hans", "zh_hans", "zho-hans", "zho_hans", "chs",
    "chi_sim", "chi-hans", "chi_hans", "zh-sg", "zh_sg", "zh-hans-cn", "zh-my",
})
TRAD_TAGS: frozenset[str] = frozenset({
    "zh-tw", "zh_tw", "zh-hant", "zh_hant", "zho-hant", "zho_hant", "zh-hk",
    "zh_hk", "zh-mo", "zh_mo", "cht", "chi_tra", "chi-hant", "chi_hant", "zh-hant-tw",
    "zh-hant-hk",
})
GENERIC_ZH_TAGS: frozenset[str] = frozenset({"zh", "chi", "zho", "chn", "chinese", "cmn", "yue"})

_TITLE_SIMP = re.compile(r"简|簡體|簡中|(?<![a-z])(chs|sc|gb|hans|zh-?cn|zh-?hans)(?![a-z])")
_TITLE_TRAD = re.compile(r"繁|正體|(?<![a-z])(cht|tc|big5|hant|zh-?tw|zh-?hk|zh-?hant)(?![a-z])")
_TITLE_ZH = re.compile(r"中文|中字|国语|國語|汉语|漢語|chinese|中英|中日|双语|雙語")

# 字符类别
_KANA = re.compile(r"[぀-ヿㇰ-ㇿ]")
_HANGUL = re.compile(r"[가-힯ᄀ-ᇿ㄰-㆏]")
_LATIN = re.compile(r"[A-Za-z]")


def is_hanzi(ch: str) -> bool:
    """判断字符是否为汉字（基本区与扩展 A 区、兼容区）。"""
    code = ord(ch)
    return 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF


def _count(text: str) -> tuple[int, int, int, int]:
    """返回 (汉字, 假名, 谚文, 拉丁字母) 数量。"""
    hanzi = sum(1 for ch in text if is_hanzi(ch))
    kana = len(_KANA.findall(text))
    hangul = len(_HANGUL.findall(text))
    latin = len(_LATIN.findall(text))
    return hanzi, kana, hangul, latin


def cjk_ratio(text: str) -> float:
    """汉字占「拉丁字母 + 汉字 + 假名 + 谚文」的比例；没有任何有效字符时返回 0。"""
    hanzi, kana, hangul, latin = _count(text)
    total = hanzi + kana + hangul + latin
    return hanzi / total if total else 0.0


def kana_ratio(text: str) -> float:
    """假名占「汉字 + 假名」的比例，比例高时可判为日文。"""
    hanzi, kana, _, _ = _count(text)
    total = hanzi + kana
    return kana / total if total else 0.0


@dataclass
class ChineseAnalysis:
    """中文判定结果与统计明细。"""

    result: str
    hanzi: int = 0
    simp: int = 0
    trad: int = 0
    zh_lines: int = 0
    other_lines: int = 0
    script: str = ""  # 非中文时的主要文字：日文 / 韩文 / 英文等拉丁文字
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """转换为可序列化的字典。"""
        return {
            "result": self.result,
            "hanzi": self.hanzi,
            "simp": self.simp,
            "trad": self.trad,
            "zh_lines": self.zh_lines,
            "other_lines": self.other_lines,
            "script": self.script,
        }


def _dominant_script(kana: int, hangul: int, latin: int) -> str:
    """根据字符数量推断非中文字幕的主要文字。"""
    best = max((kana, "日文"), (hangul, "韩文"), (latin, "英文"))
    return best[1] if best[0] > 0 else ""


def analyze_chinese(text: str | list[str]) -> ChineseAnalysis:
    """分析字幕文本，返回简繁判定及统计明细。

    :param text: 字幕全文或已拆分的对白行
    """
    lines = text.splitlines() if isinstance(text, str) else [ln for item in text for ln in str(item).splitlines()]
    zh_text: list[str] = []
    zh_lines = other_lines = 0
    total_kana = total_hangul = total_latin = 0
    for line in lines:
        hanzi, kana, hangul, latin = _count(line)
        total_kana += kana
        total_hangul += hangul
        total_latin += latin
        if kana or hangul:
            other_lines += 1
        elif hanzi:
            zh_lines += 1
            zh_text.append(line)
        elif latin:
            other_lines += 1

    joined = "".join(zh_text)
    hanzi = sum(1 for ch in joined if is_hanzi(ch))
    simp = sum(1 for ch in joined if ch in SIMP_CHARS)
    trad = sum(1 for ch in joined if ch in TRAD_CHARS)
    analysis = ChineseAnalysis(INSUFFICIENT, hanzi=hanzi, simp=simp, trad=trad,
                               zh_lines=zh_lines, other_lines=other_lines)

    # 与日文/韩文共存时，中文行占比过低视为日韩字幕中零星的纯汉字行
    has_cjk_foreign = total_kana >= MIN_KANA_FOR_NON_CHINESE or total_hangul >= MIN_KANA_FOR_NON_CHINESE
    zh_share = zh_lines / (zh_lines + other_lines) if (zh_lines + other_lines) else 0.0
    if hanzi < MIN_HANZI or (has_cjk_foreign and zh_share < MIN_ZH_LINE_SHARE):
        foreign = total_kana + total_hangul
        if foreign >= MIN_KANA_FOR_NON_CHINESE or total_latin >= MIN_LATIN_FOR_NON_CHINESE:
            analysis.result = NON_CHINESE
            analysis.script = _dominant_script(total_kana, total_hangul, total_latin)
        return analysis

    markers = simp + trad
    if markers < MIN_MARKERS:
        return analysis
    ratio = simp / markers
    if ratio >= HANS_RATIO:
        analysis.result = ZH_HANS
    elif ratio <= HANT_RATIO:
        analysis.result = ZH_HANT
    elif simp >= MIN_SIDE_MARKERS and trad >= MIN_SIDE_MARKERS:
        analysis.result = ZH_MIXED
    else:
        analysis.result = ZH_HANS if simp > trad else ZH_HANT
    return analysis


def classify_chinese(text: str | list[str]) -> str:
    """返回 zh-hans / zh-hant / zh-mixed / non-chinese / insufficient 之一。"""
    return analyze_chinese(text).result


def common_hanzi_score(text: str) -> int:
    """统计常用汉字数量，用于在多种可能的解码结果中选出最可信的一种。"""
    return sum(1 for ch in text if ch in COMMON_HANZI)


def tag_hint(language: str | None, title: str | None) -> str | None:
    """根据字幕轨语言标签与标题推断简繁。

    :return: zh-hans / zh-hant / zh-mixed / zh（中文但未区分简繁）/ other（明确的其他语言）/ None（无信息）
    """
    lang = (language or "").strip().lower()
    text = (title or "").strip().lower()
    simp = bool(_TITLE_SIMP.search(text))
    trad = bool(_TITLE_TRAD.search(text))
    if simp and trad:
        return ZH_MIXED
    if lang in SIMP_TAGS or simp:
        return ZH_HANS
    if lang in TRAD_TAGS or trad:
        return ZH_HANT
    if lang in GENERIC_ZH_TAGS or lang.startswith("zh") or _TITLE_ZH.search(text):
        return "zh"
    if lang and lang not in {"und", "unk", "mul", "zxx"}:
        return "other"
    return None
