"""Synthetic scenario location preference used only to break equal-score ranking ties."""

# Province membership, including inland cities in coastal provinces. Unknown city
# labels receive no preference and remain eligible; no coordinate inference.
COASTAL_CITIES = frozenset("""
天津 上海
石家庄 唐山 秦皇岛 邯郸 邢台 保定 张家口 承德 沧州 廊坊 衡水
沈阳 大连 鞍山 抚顺 本溪 丹东 锦州 营口 阜新 辽阳 盘锦 铁岭 朝阳 葫芦岛
南京 无锡 徐州 常州 苏州 南通 连云港 淮安 盐城 扬州 镇江 泰州 宿迁
杭州 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 舟山 台州 丽水
福州 厦门 莆田 三明 泉州 漳州 南平 龙岩 宁德
济南 青岛 淄博 枣庄 东营 烟台 潍坊 济宁 泰安 威海 日照 临沂 德州 聊城 滨州 菏泽
广州 韶关 深圳 珠海 汕头 佛山 江门 湛江 茂名 肇庆 惠州 梅州 汕尾 河源 阳江 清远 东莞 中山 潮州 揭阳 云浮
南宁 柳州 桂林 梧州 北海 防城港 钦州 贵港 玉林 百色 贺州 河池 来宾 崇左
海口 三亚 三沙 儋州 五指山 琼海 文昌 万宁 东方
""".split())


def prefers_coastal_city(city: str | None) -> bool:
    return (city or "").strip().removesuffix("市") in COASTAL_CITIES


def opportunity_sort_key(row):
    return (-float(row["rank_score"]), not prefers_coastal_city(row["city"]), row["canonical_id"])
