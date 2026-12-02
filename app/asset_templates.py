# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 内置模板的提示词/风格词表是数据，审计跳过
"""资产库内置「提示词模板」。

与 `assets`（文件 + SQLite 索引）分开：模板没有物理文件，塞进 assets 表会
破坏「每行必有一条落盘媒体」的模型（url 唯一、purge 删文件、sha1 去重都用不上）。
所以模板是独立只读数据层——资产页新增「模板」tab 展示它，点开只让用户填
「人物描述」（可选风格），前端把占位符替换成最终提示词，再去生图 / 复制。

占位符约定：`{人物描述}`、`{风格}`。前端 render(template, values) 做替换，
未填的风格回退到模板默认风格。一个模板自带推荐参数（宽高 / 比例 / 负面词），
让「只改人物描述就能快速生成」真正一步到位。
"""
from __future__ import annotations

from typing import Any

# 四视图横版写实设定图的提示词主体。四格从左到右：
# 正面胸像 / 正面全身 / 侧面全身 / 背面全身；影棚灰底、均匀柔光、写实。
_FOUR_VIEW_BODY = (
    "一张角色四视图设定图，单一画面从左到右并排四格："
    "第一格正面胸像，第二格正面全身站姿，第三格正侧面全身站姿，第四格背面全身站姿。"
    "四格中的人物必须是同一个角色：五官、发型、发色、体型、服装、配饰、配色完全一致，"
    "取景高度与人物比例统一，站在同一水平线上。\n"
    "人物设定：{人物描述}\n"
    "风格：{风格}\n"
    "画面规格：横版四格排版，中性影棚灰背景，均匀柔光、无投影、无分隔线、无白边，"
    "角色设定图 / 定妆照风格，写实细节，全身格从头顶到鞋底完整入画。"
)

_FOUR_VIEW_NEGATIVE = (
    "多个不同角色，四格之间人物不一致，五官或服装漂移，"
    "分格边框，白色背景，彩色背景，杂乱背景，多余道具，字幕文字，水印，"
    "畸形手指，多余肢体，脸部崩坏，低质量，模糊，噪点"
)

# 风格词表：用户可覆盖 {风格}；label 是界面显示，prompt 是落到提示词里的词。
_FOUR_VIEW_STYLES: list[dict] = [
    {"id": "realistic", "label": "写实影棚", "prompt": "写实摄影，超清细节，真实皮肤质感，影棚人像"},
    {"id": "anime", "label": "日系动漫", "prompt": "日系动画风格，干净线稿，赛璐璐上色，平涂光影"},
    {"id": "chinese", "label": "国风插画", "prompt": "中国风插画，工笔重彩，淡雅设色，东方美学"},
    {"id": "3d", "label": "3D 次世代", "prompt": "3D 次世代游戏角色，PBR 材质，细腻建模，全局光照"},
    {"id": "ink", "label": "水墨写意", "prompt": "水墨写意风格，留白构图，墨色晕染，东方韵味"},
]

TEMPLATES: list[dict] = [
    {
        "id": "four-view-character",
        "name": "人物四视图 · 写实设定图",
        "desc": "只填人物描述即可生成四格横版设定图（正面胸像 / 正面全身 / 侧面全身 / 背面全身）。风格可切换。",
        "kind": "image",
        "category": "人物",
        "tags": ["人物/四视图", "人物/角色设定", "模板"],
        "icon": "◫",
        "fields": [
            {"key": "人物描述", "label": "人物描述", "type": "textarea", "required": True,
             "placeholder": "例：年轻女性，齐肩黑发，杏眼，身穿米色风衣与牛仔裤，脚穿白色运动鞋",
             "hint": "描述外貌、发型、服装、配色。越具体，四格之间越一致。"},
            {"key": "风格", "label": "风格", "type": "select", "required": False,
             "options": _FOUR_VIEW_STYLES, "hint": "不选则用默认「写实影棚」"},
        ],
        "prompt_template": _FOUR_VIEW_BODY,
        "negative_prompt": _FOUR_VIEW_NEGATIVE,
        "defaults": {"风格": _FOUR_VIEW_STYLES[0]["prompt"]},
        "params": {"width": 2048, "height": 1152, "aspect": "16:9", "megapixels": None},
        "placeholder_tokens": ["人物描述", "风格"],
    },
]


# ------------------------------------------------------------------ 六视图
# 与四视图的差别不只是多两格：四视图是「正面胸像 + 三个全身」，看的是服装与体型；
# 六视图是「上排三个胸像 + 下排三个全身」，看的是**脸在侧后方还认不认得出**。
# 分镜里一旦出现背身、侧脸、越肩，只靠四视图定不住身份，模型会自己捏一张脸。
_SIX_VIEW_BODY = (
    "一张角色六视图设定图，单一画面按 3 列 × 2 行排布六格，六格人物必须是同一个角色。\n"
    "上排从左到右：正面胸像、90 度侧面胸像、背面胸像。\n"
    "下排从左到右：正面全身站姿、90 度侧面全身站姿、背面全身站姿。\n"
    "人物设定：{人物描述}\n"
    "风格：{风格}\n"
    "六格中的五官、发型、发色、肤色、体型、服装、配饰、鞋履完全一致；"
    "各格取景高度与头部比例统一，站在同一条水平线上，视线方向与画幅平行。\n"
    "画面规格：竖版 3×2 网格，纯净浅灰背景，均匀柔光、无投影、无分隔线、无文字，"
    "角色设定摄影棚照，全身格从头顶到鞋底完整入画。"
)

_SIX_VIEW_NEGATIVE = (
    "多个不同角色，六格之间人物不一致，五官漂移，服装变化，发色变化，"
    "侧面格画成正脸，背面格露出五官，格子数量错误，分格边框，"
    "纯白过曝背景，杂乱背景，字幕文字，水印，畸形手指，多余肢体，"
    "脸部崩坏，低质量，模糊，噪点"
)

# ------------------------------------------------------------------ 场景卡
# 场景图最容易出的两个毛病：一是被拍成「棚拍平光」（有物件、没空气），
# 二是尺度丢失（万米高空拍成室内）。所以每类场景卡把三件事做成必填位：
# 光型 / 空气介质 / 前景景深。这三样参考图给不了，只能写。
_SCENE_FIELDS = [
    {"key": "场景描述", "label": "场景描述", "type": "textarea", "required": True,
     "placeholder": "例：黄昏的旧祠堂，青砖地面，正中一张供桌，两侧各三根立柱",
     "hint": "写空间结构与固定陈设，不要写情绪词（「压抑」「肃杀」会变成通用滤镜）。"},
]


def _scene_template(tid: str, name: str, desc: str, category: str, tags: list[str],
                    body: str, negative: str, lights: list[dict],
                    airs: list[dict], params: dict, anchor: str) -> dict:
    """场景卡的公共骨架。

    每张卡只差三件事：光型选项、空气选项、以及「这类场景特有的一句话尺度锚定」。
    把骨架抽出来是为了以后加第七类、第八类场景时只写数据，不抄结构。
    """
    return {
        "id": tid, "name": name, "desc": desc, "kind": "image",
        "category": "场景", "tags": tags, "icon": "▤",
        "fields": _SCENE_FIELDS + [
            {"key": "光型", "label": "光型", "type": "select", "required": False,
             "options": lights, "hint": "光位与光质。只写「电影感」不会有光，写清光源从哪来。"},
            {"key": "空气", "label": "空气与前景", "type": "select", "required": False,
             "options": airs, "hint": "烟尘雾汽 + 前景遮挡。两样都没有，出来就是平光片。"},
        ],
        "prompt_template": body + "\n画面规格：" + anchor,
        "negative_prompt": negative,
        "defaults": {"光型": lights[0]["prompt"], "空气": airs[0]["prompt"]},
        "params": params,
        "placeholder_tokens": ["场景描述", "光型", "空气"],
    }


_SKY_TEMPLATE = _scene_template(
    "scene-sky", "场景卡 · 高空天象", "云层 / 雷暴 / 天穹。万米高空最容易拍成棚拍，靠绝对尺度与云的持续运动撑住。",
    "场景", ["场景/高空", "场景/天象", "模板"],
    "场景：{场景描述}\n光线：{光型}\n空气与前景：{空气}",
    "静止的云，云像背景板，棚拍感，室内，尺度丢失，纯色平面光，"
    "低质量，模糊，噪点，文字，水印",
    [
        {"id": "thunder", "label": "雷暴脉冲硬光", "prompt":
         "主光源为远处间歇性枝状闪电的脉冲式硬光，闪电劈下时把云海照成冷冽钢青色，随即沉入靛黑；"
         "辅以云隙间弥漫的微弱天光，勾出云的体积"},
        {"id": "sunset", "label": "云海日出逆光", "prompt":
         "太阳位于画面深处的云海下方，逆光把云层边缘烧成橙红并形成清晰的金色轮廓线，"
         "云体正面沉在冷蓝阴影里"},
        {"id": "holy", "label": "云隙光柱", "prompt":
         "一束束平行的硬质光柱从厚云缝隙斜射到云海上，光柱边缘清晰、内部有可见浮尘，"
         "光柱之外的区域保持深灰"},
    ],
    [
        {"id": "flow", "label": "高速流动的云汽", "prompt":
         "云汽持续高速流动，边缘不断翻卷重组；近景一层半透明的薄云快速掠过镜头前方形成虚化遮挡"},
        {"id": "rain", "label": "雨幕与雾", "prompt":
         "细密雨幕斜切整个画面，空气中有可见水汽与悬浮水珠；近景一道被风吹弯的雨线虚化"},
        {"id": "dust", "label": "尘埃与电离粒子", "prompt":
         "空气里悬浮着被光照亮的细微尘埃与电离粒子；前景一片飘动的织物边缘虚化"},
    ],
    {"width": 1344, "height": 768, "aspect": "16:9", "megapixels": None},
    "主体在画面中占比不超过五分之一，画面中给出「万米高空」「直径数百米」这类绝对尺度，"
    "让人一眼看出这不是室内；写实细节，体积感云层。",
)

_PALACE_TEMPLATE = _scene_template(
    "scene-palace", "场景卡 · 宫殿殿宇", "大殿 / 朝堂 / 御座。核心风险是柱子被复制成无限走廊、群臣脸糊成一片。",
    "场景", ["场景/宫殿", "场景/古风", "模板"],
    "场景：{场景描述}\n光线：{光型}\n空气与前景：{空气}",
    "无限重复的柱林，柱子数量不对，群臣面部清晰可辨，地面消失，"
    "棚拍感，低质量，模糊，噪点，文字，水印",
    [
        {"id": "window", "label": "高侧窗光柱", "prompt":
         "高大侧窗投下数道斜向的硬质光柱，光柱内有可见浮尘，地面被切成长条明暗，"
         "整体上暗下亮"},
        {"id": "candle", "label": "烛火暖点 + 金饰反光", "prompt":
         "光源为两侧成排烛火的密集暖点，金饰、漆柱与铜器各自出现细小锐利的高光，"
         "远离烛火的上部空间沉入暗部"},
        {"id": "rim", "label": "侧逆光勾边", "prompt":
         "主光从大殿深处逆着人物打来，人物与柱子的边缘被勾出一圈冷白轮廓光，正面留在暗部"},
    ],
    [
        {"id": "incense", "label": "香烟与浮尘", "prompt":
         "空气中有缓慢上升的香烟与浮尘，被光柱照出层次；前景一根虚化的烛台挡住画面下缘"},
        {"id": "still", "label": "静止的空气", "prompt":
         "空气几乎静止，只有极细的浮尘在光柱里缓慢漂移；前景一道垂落的帷幔边缘虚化"},
    ],
    {"width": 1344, "height": 768, "aspect": "16:9", "megapixels": None},
    "画面纵深清晰：几进、几根立柱（左右各四，共八根）、台阶级数与御座位置都能数清；"
    "远景人影只见轮廓与冠冕，面部细节不可辨；写实细节，青石或金砖地面有克制反光。",
)

_FOREST_TEMPLATE = _scene_template(
    "scene-forest", "场景卡 · 山林野地", "溪流 / 崖 / 密林 / 荒野。草会长满画面、水面像玻璃是这类场景的两个固定崩点。",
    "场景", ["场景/山林", "场景/自然", "模板"],
    "场景：{场景描述}\n光线：{光型}\n空气与前景：{空气}",
    "植物长满画面，草高过膝，水面像玻璃，地面消失，棚拍感，"
    "低质量，模糊，噪点，文字，水印",
    [
        {"id": "canopy", "label": "树冠漏光丁达尔", "prompt":
         "阳光从高处树冠的缝隙漏下，形成数道斜射的丁达尔光柱，落在溪流与地面石子上，"
         "光柱之间是深绿阴影"},
        {"id": "dusk", "label": "黄昏侧逆光", "prompt":
         "低角度的黄昏暖光从画面侧后方向打来，树皮与草叶边缘被镀上橙金色，"
         "朝向镜头的一面沉在冷绿暗部"},
        {"id": "overcast", "label": "阴天漫射", "prompt":
         "厚云遮日的漫射天光，没有直射阴影，靠物体自身的固有色与湿润度拉开层次"},
    ],
    [
        {"id": "mist", "label": "湿润雾气 + 落叶前景", "prompt":
         "空气湿润，林间有薄雾在低处流动；前景几片落叶与低矮野花虚化，草高不超过膝盖"},
        {"id": "water", "label": "水汽与溪流反光", "prompt":
         "溪流有坡度、水流湍急，水面持续有细碎波纹与气泡，不断有小石子被冲刷下来；"
         "空气中有可见水汽"},
    ],
    {"width": 1344, "height": 768, "aspect": "16:9", "megapixels": None},
    "地面明确可辨（石子、落叶、泥、草），溪边植被低矮不遮挡视线；"
    "写实自然光，景深自然，远处树木逐层虚化。",
)

_ROOM_TEMPLATE = _scene_template(
    "scene-room", "场景卡 · 室内房间", "卧室 / 办公室 / 包厢。核心风险是家具在不同镜头里自己换位置。",
    "场景", ["场景/室内", "场景/现代", "模板"],
    "场景：{场景描述}\n光线：{光型}\n空气与前景：{空气}",
    "家具位置漂移，陈设每镜重排，影子方向不一致，纯白过曝，"
    "低质量，模糊，噪点，文字，水印",
    [
        {"id": "curtain", "label": "纱帘漫射窗光", "prompt":
         "主光为透过纱帘的漫射日光，窗框在墙面与地面投下柔和但边界清楚的影子，"
         "室内靠窗一侧明显亮于内侧"},
        {"id": "lamp", "label": "台灯暖点 + 屏幕冷光", "prompt":
         "光源是近处一盏台灯的暖黄光点与桌上一块屏幕的冷白光，两色在人物与家具上分层，"
         "房间角落沉入暗部"},
        {"id": "night", "label": "夜景实用光源", "prompt":
         "只保留室内实用光源：门口漏进的走廊光、床头一盏小灯、窗外街灯的斜切光斑，"
         "整体低照度，暗部保留细节"},
    ],
    [
        {"id": "dust", "label": "窗光浮尘 + 家具前景", "prompt":
         "窗光里有缓慢漂移的浮尘；前景一件家具（椅背或桌角）虚化挡住画面一侧，形成纵深"},
        {"id": "clean", "label": "干净空气 + 门框前景", "prompt":
         "空气干净通透；前景一道门框或墙角虚化，把画面收进室内"},
    ],
    {"width": 1344, "height": 768, "aspect": "16:9", "megapixels": None},
    "固定陈设清单完整可辨（窗、沙发、茶几、床、门各自的方向与位置），"
    "地面与墙面材质清楚，室内尺度真实；写实摄影，景深自然。",
)

TEMPLATES += [
    {
        "id": "six-view-character",
        "name": "人物六视图 · 设定图",
        "desc": "上排三个胸像 + 下排三个全身（正 / 侧 90° / 背）。比四视图多两个胸像，用来锁住背身与侧脸的身份；配合参考图使用效果最稳。",
        "kind": "image",
        "category": "人物",
        "tags": ["人物/六视图", "人物/角色设定", "模板"],
        "icon": "▥",
        "fields": [
            {"key": "人物描述", "label": "人物描述", "type": "textarea", "required": True,
             "placeholder": "例：年轻女性，齐肩黑发，杏眼，米色风衣配牛仔裤，白色运动鞋",
             "hint": "写外貌、发型、服装、配色。侧面与背面格靠这些描述保持一致。"},
            {"key": "风格", "label": "风格", "type": "select", "required": False,
             "options": _FOUR_VIEW_STYLES, "hint": "不选则用默认「写实影棚」"},
        ],
        "prompt_template": _SIX_VIEW_BODY,
        "negative_prompt": _SIX_VIEW_NEGATIVE,
        "defaults": {"风格": _FOUR_VIEW_STYLES[0]["prompt"]},
        "params": {"width": 1024, "height": 1536, "aspect": "2:3", "megapixels": None},
        "placeholder_tokens": ["人物描述", "风格"],
    },
    _SKY_TEMPLATE,
    _PALACE_TEMPLATE,
    _FOREST_TEMPLATE,
    _ROOM_TEMPLATE,
]


def list_templates(kind: str = "") -> list[dict]:
    """模板列表（可按 kind 过滤），返回的是浅拷贝，调用方改不脏数据源。"""
    want = str(kind or "").strip()
    return [dict(item) for item in TEMPLATES
            if not want or str(item.get("kind")) == want]


def get_template(template_id: str) -> dict:
    for item in TEMPLATES:
        if item["id"] == str(template_id or ""):
            return dict(item)
    raise KeyError(str(template_id or ""))


def render(template_id: str, values: dict | None = None) -> dict:
    """把用户填的值套进模板：返回最终提示词 / 负面词 / 推荐参数 / 缺的必填项。

    风格留空回退模板默认；{人物描述} 这类必填项没给就记进 missing，前端提示用户。
    """
    tpl = get_template(template_id)
    given = dict(values or {})
    merged = dict(tpl.get("defaults") or {})
    for key, value in given.items():
        if value is not None and str(value).strip():
            merged[str(key)] = str(value).strip()

    def fill(text: str) -> str:
        out = str(text or "")
        for token in tpl.get("placeholder_tokens") or []:
            out = out.replace("{" + token + "}", str(merged.get(token, "")))
        return out

    missing = [f["label"] for f in tpl.get("fields") or []
               if f.get("required") and not str(merged.get(f["key"], "")).strip()]
    return {
        "id": tpl["id"],
        "name": tpl["name"],
        "prompt": fill(tpl.get("prompt_template")),
        "negative_prompt": fill(tpl.get("negative_prompt")),
        "params": dict(tpl.get("params") or {}),
        "missing": missing,
    }
