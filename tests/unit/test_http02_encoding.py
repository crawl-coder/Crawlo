"""
HTTP-02 编码检测：无 charset 声明的中 / 繁中 / 日 / 韩 / 俄 / 西欧页面语料。
- 新判定全部正确（此前繁中、日、韩、德、西语被 GB18030 安全阀或东亚兜底判成 gb18030，[09 B5]）；
- GB18030 安全阀只在 chardet 给出单字节西欧编码时生效，仍能纠正 chardet 把 GBK 判成 latin-1；
- ``LEGACY_ENCODING_GB18030_VALVE=True`` 恢复旧判定；
- chardet 只看前 64KB；``crawlo.utils.encoding`` 仍可导入。
"""

import pytest

import crawlo.http._encoding as encoding_module
from crawlo.http._encoding import CHARDET_SAMPLE_SIZE, EncodingDetector

ZH = (
    "北京是中华人民共和国的首都，也是全国的政治中心、文化中心、国际交往中心和科技创新中心。"
    "这座城市拥有三千多年的建城史和八百多年的建都史，故宫、天坛、长城等名胜古迹吸引着来自世界各地的游客。"
    "近年来，北京在交通、教育、医疗等方面持续改善，地铁线路不断延伸，城市面貌日新月异。"
    "春天的颐和园桃花盛开，夏天的什刹海荷叶田田，秋天的香山红叶满山，冬天的北海公园银装素裹。"
)
ZHTW = (
    "臺灣位於東亞，是一個多元文化交融的島嶼。臺北的夜市以小吃聞名，牛肉麵、珍珠奶茶與滷肉飯都是遊客必嚐的美食。"
    "阿里山的日出與雲海、日月潭的湖光山色、太魯閣的峽谷景觀，都展現了這片土地豐富的自然之美。"
)
JA = (
    "東京は日本の首都であり、世界でも有数の大都市です。浅草寺や明治神宮などの歴史的な建造物と、"
    "渋谷や新宿の近代的な高層ビルが共存しています。春には上野公園で桜が満開になり、多くの人々が花見を楽しみます。"
    "日本料理は寿司、天ぷら、ラーメンなど種類が豊富で、季節ごとの食材を大切にする文化があります。"
)
KO = (
    "서울은 대한민국의 수도이자 최대 도시입니다. 경복궁과 창덕궁 같은 조선 시대의 궁궐과 "
    "남산타워, 한강 공원 등 다양한 명소가 있습니다. 서울의 지하철은 노선이 많고 편리하여 시민과 관광객 모두에게 "
    "중요한 교통수단입니다. 한국 음식은 김치, 불고기, 비빔밥 등이 유명하며 세계적으로 사랑받고 있습니다."
)
RU = (
    "Москва - столица России, крупнейший по численности населения город страны. "
    "Красная площадь, Кремль и собор Василия Блаженного известны во всём мире. "
    "Московское метро считается одним из самых красивых в мире: многие станции украшены мозаикой, "
    "скульптурами и люстрами. Зимой город покрывается снегом, а летом парки наполняются отдыхающими."
)
FR = (
    "Paris est la capitale de la France et l'une des villes les plus visitées au monde. "
    "La tour Eiffel, le musée du Louvre et la cathédrale Notre-Dame attirent des millions de touristes. "
    "Les cafés, les boulangeries et les marchés font partie de la vie quotidienne des Parisiens; "
    "on y déguste des croissants, des crêpes et du fromage à toute heure de la journée."
)
DE = (
    "Berlin ist die Hauptstadt Deutschlands und eine der größten Städte Europas. "
    "Das Brandenburger Tor, der Reichstag und die Museumsinsel gehören zu den bekanntesten Sehenswürdigkeiten. "
    "Die Stadt ist für ihre lebendige Kulturszene, ihre Parks und ihre Geschichte berühmt; "
    "überall findet man gemütliche Cafés, Bäckereien und Biergärten."
)
ES = (
    "Madrid es la capital de España y la ciudad más poblada del país. El Museo del Prado, "
    "el Palacio Real y el parque del Retiro son lugares imprescindibles. La gastronomía española, "
    "con tapas, paella y jamón ibérico, es famosa en todo el mundo; la vida nocturna empieza tarde y termina al amanecer."
)


def _page(text, n=3):
    body = "".join(f"<p>{text}</p>\n" for _ in range(n))
    return f"<html><head><title>t</title></head><body>\n{body}</body></html>"


CORPUS = [
    ("zh-gbk", "gbk", ZH),
    ("zh-gb18030", "gb18030", ZH),
    ("zh-big5", "big5", ZHTW),
    ("ja-shift_jis", "shift_jis", JA),
    ("ja-euc_jp", "euc_jp", JA),
    ("ko-euc_kr", "euc_kr", KO),
    ("ko-cp949", "cp949", KO),
    ("ru-cp1251", "cp1251", RU),
    ("ru-koi8_r", "koi8_r", RU),
    ("fr-cp1252", "cp1252", FR),
    ("de-cp1252", "cp1252", DE),
    ("es-latin1", "latin-1", ES),
    ("zh-utf8", "utf-8", ZH),
    ("ko-utf8", "utf-8", KO),
]
# 旧判定的已知误判（[09 B5]）
LEGACY_WRONG = {
    "zh-big5",
    "ja-shift_jis",
    "ja-euc_jp",
    "ko-euc_kr",
    "ko-cp949",
    "de-cp1252",
    "es-latin1",
}


@pytest.fixture
def legacy(monkeypatch):
    def set_legacy(value):
        monkeypatch.setattr(EncodingDetector, "legacy_gb18030_valve", value)

    return set_legacy


def _decodes_correctly(enc, text):
    html = _page(text)
    body = html.encode(enc)
    detected = EncodingDetector.detect(body)
    return body.decode(detected) == html, detected


@pytest.mark.parametrize("name,enc,text", CORPUS, ids=[c[0] for c in CORPUS])
def test_corpus_detected_correctly(name, enc, text, legacy):
    legacy(False)
    ok, detected = _decodes_correctly(enc, text)
    assert ok, f"{name} 被判为 {detected}"


@pytest.mark.parametrize("name,enc,text", CORPUS, ids=[c[0] for c in CORPUS])
def test_legacy_switch_restores_old_detection(name, enc, text, legacy):
    legacy(True)
    ok, detected = _decodes_correctly(enc, text)
    assert ok is (name not in LEGACY_WRONG), detected


def test_valve_still_corrects_gbk_misjudged_as_latin1(monkeypatch, legacy):
    legacy(False)

    class FakeChardet:
        @staticmethod
        def detect(data):
            return {"encoding": "ISO-8859-1", "confidence": 0.7}

    monkeypatch.setattr(encoding_module, "_chardet_mod", FakeChardet)
    assert EncodingDetector.detect(_page(ZH).encode("gbk")) == "gb18030"
    # 西欧文本即使被同样判成 latin-1，也不会被安全阀改判
    assert EncodingDetector.detect(_page(DE).encode("cp1252")) != "gb18030"


def test_chardet_sees_only_first_64kb(monkeypatch, legacy):
    legacy(False)
    seen = []

    class FakeChardet:
        @staticmethod
        def detect(data):
            seen.append(len(data))
            return {"encoding": "cp1251", "confidence": 0.9}

    monkeypatch.setattr(encoding_module, "_chardet_mod", FakeChardet)
    body = _page(RU, n=2000).encode("cp1251")
    assert len(body) > CHARDET_SAMPLE_SIZE
    assert body.decode(EncodingDetector.detect(body)) == body.decode("cp1251")
    assert max(seen) == CHARDET_SAMPLE_SIZE


def test_utils_encoding_reexport():
    from crawlo.utils import EncodingDetector as via_utils
    from crawlo.utils.encoding import EncodingDetector as via_package
    from crawlo.utils.encoding.encoding_detector import detect_encoding

    assert via_utils is via_package is EncodingDetector
    assert detect_encoding("中文".encode("utf-8")) == "utf-8"


# 决策 3 的中文侧测量：短页面 / 少量汉字 / 中英混排 / 生僻字 / 繁体用 GBK 编码，新旧判定都必须正确
ZH_SAMPLES = {
    "title-only": "<html><head><title>北京新闻</title></head><body>hello world</body></html>",
    "short-para": "<p>今天天气很好。</p>",
    "mixed-en": "<html><body><h1>Product 产品介绍</h1><p>Price: 99 元，包邮。Free shipping.</p></body></html>",
    "rare-chars": "<p>镕基、喆、昇、堃、赟、珺等人名用字。</p>" * 3,
    "trad-in-gbk": "<p>中華民國與臺灣的歷史文化。</p>" * 3,
}


@pytest.mark.parametrize("legacy_valve", [False, True])
@pytest.mark.parametrize("enc", ["gbk", "gb18030"])
@pytest.mark.parametrize("name", sorted(ZH_SAMPLES))
def test_chinese_pages_not_regressed(name, enc, legacy_valve, legacy):
    legacy(legacy_valve)
    html = ZH_SAMPLES[name]
    body = html.encode(enc)
    assert body.decode(EncodingDetector.detect(body)) == html
