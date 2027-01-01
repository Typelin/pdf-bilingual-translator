"""Source-script detection and Traditional Chinese passthrough policy.

Determines whether a PDF's extracted text is pure Traditional Chinese
(passthrough with zero LLM tokens), mixed Traditional/Simplified Chinese
(minimal conversion keeping existing Traditional wording), Simplified Chinese
(convert to Taiwan zh-TW), or another language. Pure Python, zero extra
dependencies, using strictly unambiguous Simplified/Traditional pairs so shared
Han glyphs (such as 台/臺, 後/后, 里, 干, 准, 范, 于) never cause false hits.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")
_LATIN = re.compile(r"[A-Za-z]")

# Verified (Simplified, Traditional) single-character pairs.
_S2T_PAIRS = (
    "这這为為们們个個说說时時来來对對经經开開国國过過实實发發学學点點电電"
    "体體机機现現长長见見产產种種应應与與关關进進问問还還样樣么麼从從没沒"
    "头頭处處业業动動车車将將当當战戰两兩义義给給让讓认認议議记記许許论論"
    "识識证證评評调調访訪诊診详詳误誤诱誘课課谁誰谈談询詢诸諸诺諾谢謝谦謙"
    "谨謹谱譜训訓诉訴计計讨討读讀译譯词詞话話该該设設订訂书書图圖馆館软軟"
    "务務网網终終户戶获獲无無碍礙显顯倾傾导導脑腦买買卖賣费費钱錢银銀农農"
    "医醫药藥疗療卫衛签簽选選难難响響丽麗广廣门門闭閉队隊阳陽阴陰阵陣阶階"
    "险險际際陆陸陈陳随隨隐隱东東丝絲专專临臨举舉乐樂习習乡鄉乱亂争爭亏虧"
    "亚亞亲親亿億仅僅仓倉仪儀众眾优優伤傷伦倫伪偽侦偵侧側侨僑俩倆俭儉债債"
    "偿償储儲儿兒党黨兰蘭兴興养養击擊则則刚剛创創删刪剂劑剑劍剧劇劝勸劳勞"
    "势勢勋勳华華协協厂廠厅廳历歷压壓厌厭厕廁厢廂厨廚参參双雙变變叙敘叠疊"
    "叹嘆吓嚇吗嗎启啟吴吳员員哑啞唤喚围圍园園圆圓圣聖场場坏壞块塊坚堅坛壇"
    "坝壩坞塢坟墳坠墜垄壟壳殼备備复復夺奪奋奮奖獎奥奧妇婦妈媽妆妝孙孫宁寧"
    "宝寶宠寵审審宪憲宫宮宾賓寝寢寻尋寿壽尔爾尘塵尝嘗尽盡层層居居届屆岁歲"
    "岗崗岛島币幣师師帅帥帐帳带帶帮幫帧幀庆慶庐廬库庫庙廟废廢异異弃棄张張"
    "弥彌弯彎强強弹彈归歸录錄彻徹径徑态態怀懷怜憐总總恋戀恳懇恶惡恼惱惊驚"
    "惨慘惯慣戏戲扑撲执執扩擴扫掃扬揚扰擾护護报報担擔拟擬拥擁拨撥择擇挂掛"
    "挚摯挟挾挡擋挣掙挤擠挥揮损損换換据據敌敵敛斂断斷旷曠晋晉晓曉晕暈暂暫"
    "术術杀殺杂雜权權条條杨楊极極构構枪槍柜櫃标標栈棧栋棟栏欄树樹样樣桥橋"
    "档檔梦夢欢歡欧歐残殘毕畢汇匯汉漢污汙汤湯沟溝沪滬沥瀝沦淪济濟浏瀏浅淺"
    "测測浊濁浓濃浑渾涛濤涨漲润潤湿濕湾灣灯燈灵靈灾災炼煉烂爛烧燒烫燙热熱"
    "营營独獨猫貓献獻猎獵环環画畫监監盘盤盖蓋睁睜矿礦码碼砖磚确確祸禍积積"
    "称稱税稅稳穩穷窮竞競笔筆笼籠简簡筹籌紧緊级級约約红紅纹紋纳納纵縱纷紛"
    "纸紙纽紐线線练練组組细細织織绕繞绘繪络絡绝絕绞絞统統继繼绩績绪緒续續"
    "维維综綜缩縮罗羅罚罰罢罷联聯聋聾职職肾腎胁脅胆膽胜勝脏臟舱艙舰艦苹蘋"
    "荡蕩莲蓮虚虛虫蟲虾蝦虽雖蚕蠶蛮蠻补補装裝裤褲览覽觉覺观觀触觸贝貝负負"
    "贡貢财財责責贤賢败敗账賬货貨质質贩販贪貪贫貧贬貶购購贮貯贯貫贵貴贸貿"
    "贷貸贺賀贼賊资資赎贖赋賦赏賞赐賜赔賠赖賴赚賺赛賽赞贊趋趨跃躍践踐踪蹤"
    "轨軌转轉轮輪轰轟轻輕载載轿轎较較辈輩辉輝输輸辖轄迁遷迈邁运運远遠连連"
    "迟遲适適递遞邻鄰郑鄭酿釀针針钉釘钓釣钢鋼钥鑰钦欽铁鐵铃鈴铜銅销銷锁鎖"
    "锅鍋锋鋒错錯锡錫锦錦键鍵镇鎮镜鏡闲閑闷悶闸閘闹鬧闻聞阀閥阁閣阅閱阐闡"
    "陕陝雾霧频頻题題颗顆颜顏额額飘飄飞飛饭飯饮飲饰飾饱飽饼餅驱驅驰馳驳駁"
    "驾駕驻駐骄驕验驗骑騎骗騙鱼魚鲁魯鲜鮮鸟鳥鸡雞鸣鳴鸦鴉鸭鴨鸿鴻鹅鵝鹰鷹"
    "齐齊齿齒龄齡龙龍龟龜数數单單"
)

_S_CHARS = set()
_T_CHARS = set()
for _i in range(0, len(_S2T_PAIRS) - 1, 2):
    _s, _t = _S2T_PAIRS[_i], _S2T_PAIRS[_i + 1]
    if _s != _t:
        _S_CHARS.add(_s)
        _T_CHARS.add(_t)

# Exclude glyphs shared by both scripts or commonly used in valid zh-TW prose.
_AMBIGUOUS = (_S_CHARS & _T_CHARS) | set("台后里干准范于只系划松谷回斗丑克合向征")
SIMPLIFIED_ONLY = frozenset(_S_CHARS - _AMBIGUOUS)
TRADITIONAL_ONLY = frozenset(_T_CHARS - _AMBIGUOUS)


_EN_WORDS = re.compile(r"[A-Za-z][A-Za-z'-]*(?:\s+[A-Za-z][A-Za-z'-]*){3,}")
_EN_FUNC = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "of", "to", "in", "for", "on", "with", "that", "this", "these", "those",
    "and", "or", "but", "not", "we", "it", "its", "can", "will", "would",
    "should", "may", "might", "have", "has", "had", "by", "from", "as", "at",
    "if", "when", "where", "which", "who", "under", "into", "over", "than",
})


def has_english_sentence(text: str) -> bool:
    """True if text holds an English prose clause rather than isolated terms/acronyms."""
    for m in _EN_WORDS.finditer(text):
        words = m.group(0).split()
        # Allow pure acronym/part-code sequences (e.g. "NIST FIPS ML-KEM").
        non_acro = [w for w in words if not (w.isupper() and len(w) <= 6)]
        if len(non_acro) < 4:
            continue
        low = [w.lower() for w in words]
        if any(w in _EN_FUNC for w in low):
            return True
        if len(words) >= 5 and sum(1 for w in words if w[0].islower()) >= 3:
            return True
    return False


def detect_text(text: str) -> str:
    """Classify extracted text conservatively as one of:
    'zh-hant-pure', 'zh-mixed', 'zh-hans', 'ja', 'ko', 'en'.

    Passthrough ('zh-hant-pure') requires zero Simplified-only glyphs, at least
    three Traditional-only glyphs, and no embedded English prose sentences.
    """
    if not text or not text.strip():
        return "en"
    kana = len(_KANA.findall(text))
    hangul = len(_HANGUL.findall(text))
    han = len(_HAN.findall(text))
    latin = len(_LATIN.findall(text))
    if kana >= 10 and kana >= 0.05 * max(1, han + kana):
        return "ja"
    if hangul >= 10 and hangul >= 0.1 * max(1, hangul + latin):
        return "ko"
    if han < 15 or han < 0.2 * max(1, han + latin):
        return "en"
    s_hits = sum(1 for ch in text if ch in SIMPLIFIED_ONLY)
    t_hits = sum(1 for ch in text if ch in TRADITIONAL_ONLY)
    if s_hits > 0:
        if s_hits >= 3 and s_hits >= t_hits:
            return "zh-hans"
        return "zh-mixed"
    if t_hits >= 3:
        if has_english_sentence(text):
            return "en"
        return "zh-hant-pure"
    return "en"


def extract_pages_text(pdf_path: Path, pages: list[int] | None = None, max_chars: int = 0) -> str:
    """Extract text from selected 1-based pages (or all pages if None)."""
    chunks: list[str] = []
    total = 0
    with pymupdf.open(str(pdf_path)) as doc:
        targets = [p - 1 for p in pages if 1 <= p <= doc.page_count] if pages else list(range(doc.page_count))
        for idx in targets:
            t = doc[idx].get_text() or ""
            chunks.append(t)
            total += len(t)
            if max_chars and total >= max_chars:
                break
    text = "\n".join(chunks)
    return text[:max_chars] if max_chars else text


def _classify_pages(pdf_path: Path, pages: list[int] | None = None) -> list[str]:
    """Classify every requested page individually (no character cap)."""
    kinds: list[str] = []
    with pymupdf.open(str(pdf_path)) as doc:
        targets = [p - 1 for p in pages if 1 <= p <= doc.page_count] if pages else list(range(doc.page_count))
        for idx in targets:
            t = (doc[idx].get_text() or "").strip()
            # Keep short English headings, but ignore page labels and blank pages.
            letters = sum(len(pattern.findall(t)) for pattern in (_HAN, _LATIN, _KANA, _HANGUL))
            if letters < 10:
                if not re.search(r"[A-Za-z]{2,}", t) or re.fullmatch(r"(?i)page\s*\d+(?:\s*(?:/|of)\s*\d+)?", t):
                    continue
            kinds.append(detect_text(t))
    return kinds


def resolve_lang(lang_in: str, pdf_path: Path, pages: list[int] | None = None) -> tuple[str, str]:
    """Return (mode, engine_lang_in).

    Checks EVERY requested page individually with no character truncation.
    Passthrough is allowed only when all text-bearing requested pages are
    pure Traditional Chinese (or when the user explicitly chose 'zh-TW').
    """
    if lang_in == "zh-TW":
        return ("passthrough", "zh-TW")
    if lang_in in ("auto", "zh-CN"):
        kinds = _classify_pages(pdf_path, pages)
        if not kinds:
            return ("translate", "en" if lang_in == "auto" else "zh-CN")
        if all(k == "zh-hant-pure" for k in kinds):
            return ("passthrough", "zh-TW")
        if lang_in == "auto":
            for target in ("ja", "ko"):
                if target in kinds:
                    return ("translate", target)
            if "en" in kinds:
                return ("translate", "en")
        if "zh-hans" in kinds:
            return ("zh-hans", "zh-CN")
        if "zh-mixed" in kinds:
            return ("zh-mixed", "zh-CN")
        return ("translate", "en" if lang_in == "auto" else "zh-CN")
    return ("translate", lang_in)
