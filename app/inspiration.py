# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 内置灵感条目（提示词 / 成片示例 / 推荐参数）是数据，审计跳过
"""灵感市集：内置提示词 + 成片示例，一条一个「可复刻的配方」。

**当前状态（2026-11-19）**：`ITEMS` 是 **12 条本地精选**，全部来自「灵感市集」自己的
GitHub 提示词库（`prompt_sources`）：人像 / 时装 / 街景 / 商业广告 / 微缩模型各若干，
一条配一张该提示词实际生成的样片。`origin` 记「来源 id + 原始条目 id」，可回查。
另有那些来源整体走「全部来源」；前端默认来源仍是「精选」。

和 `asset_templates`（仅提示词骨架，无图）不同，这里的每一条都带一张示例成片：
作用不是给用户存图，而是让用户先看到「这套提示词出来的东西长什么样」，再决定复刻。

三条边界：
  * **只读**：条目写在代码里，用户改不了；想改就「存为我的资产」复制一份出去。
  * **不占资产库**：示例图放在 `assets/output/inspiration/`，只是静态文件，没有 DB 记录，
    不参与资产列表、不做回收站。用户点「存为我的资产」才真正入库（走 assets.capture）。
  * **收藏是轻状态**：id 落在 `data/inspiration_state.json`，不碰 SQLite —— 收藏一条灵感
    不是收藏一个文件，塞进 assets 表会破坏「每行必有一条落盘媒体」的模型。

复刻路径（前端负责跳转，这里只给料）：
  * 去生图：`/model-app.html?id=<模型>&prompt=&negative=&width=&height=`
  * 加入画布：prompt 节点（type=prompt，text）+ 参考图节点，两条节点各自独立可改。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import assets, config, prompt_sources

# 示例图目录：挂在 output 下才能被 /api/media-preview 与 assets.capture 同时认出来
# （media.resolve_asset_url 只认 /assets/input|output），也不污染 assets/input 的素材流。
IMAGE_DIR = config.OUTPUT_DIR / "inspiration"
STATE_FILE = config.DATA_DIR / "inspiration_state.json"
LOCK = threading.RLock()

_STATE_CACHE: dict[str, Any] = {"mtime": -1.0, "data": {"favorites": {}, "collected": {}}}


# --------------------------------------------------------------------------- 数据

ITEMS: list[dict] = [
    # 12 条精选（2026-11-19 第二批）：全部来自「灵感市集」里的 GitHub 提示词库，
    # 一条配一张该提示词实际生成的样片；`origin` 记来源与原始条目 id，前端不显示。
    # 提示词已把 {argument ...} 占位符替换成默认值，复刻可直接跑；
    # 原始库多为 GPT-Image / Nano Banana 写的，本地 Krea2 吃大意没问题，画面里的字会弱一些。
    # 字段：id / title / summary / category(人物|场景|道具|动物|服装|风格) / style / kind
    #   tags / image（放 assets/output/inspiration/）/ aspect / params{width,height}（推荐生图档位）
    #   model（粗标签 moss|krea2|mj|qwen，前端 pickModel 按 id 子串挑）/ prompt / negative / tip
    # 示例图不进仓库（/assets/ 在 .gitignore 里），换机后按 origin 重新下载即可。
    {
        "id": "scene-steam-locomotive",
        "title": "蒸汽机车 · 断桥风暴",
        "summary": "老式蒸汽机车冲上正在坍塌的巨型铁桥，闪电把海面劈成两半。",
        "category": "场景",
        "style": "电影感",
        "kind": "image",
        "tags": ["场景/巨物", "天气/雷暴", "风格/电影感"],
        "image": "scene-steam-locomotive.png",
        "aspect": "16:9",
        "params": {"width": 1280, "height": 720},
        "model": "krea2",
        "origin": "灵感市集 / youmind-nano-banana-pro / src:youmind-nano-banana-pro:4b95b519048b9f39",
        "prompt": (
            "超写实 4K 电影感图像，画面主体为 一列巨大的复古蒸汽机车在摇摇欲坠的巨型铁路桥上疾驰，背景是 一场看起来超自然但符合物理规律的雷暴，下方是汹涌的海洋。火车被定格在巨浪拍打下方桥梁的瞬间，闪电照亮了整个场景。前景中数百滴雨水清晰凝固，反射出微小的光影碎片。机车细节极其丰富：风化的黑色钢材、抛光的黄铜部件、发光的炉火、从阀门中喷出的逼真蒸汽、潮湿的金属表面、车轮旋转时溅起的水花和撞击铁轨产生的火花。 环境宏大壮丽：高耸的黑色悬崖没入风暴云层，远处的灯塔在暴雨中若隐若现，巨大的海浪拍击岩石，戏剧性的云层在天空中盘旋，桥下雾气缭绕，破碎的铁轨延伸至远方。画面中包含一个 透过一扇温暖明亮的火车车窗可见的孤独乘客剪影，营造出神秘感与叙事张力。 构图采用铁轨旁极低角度的视角，使机车显得庞大而充满力量感。铁轨形成的强烈引导线将视线直接引向火车。闪电提供了戏剧性的背光，在机车和蒸汽周围勾勒出明亮的轮廓。温暖的室内光线与寒冷风暴的氛围形成自然对比。照片级真实材质、物理准确的反射、逼真的雨水表现、大气透视、体积雾、电影级景深、车轮上细微的动态模糊而机车主体保持锐利、HDR 光效、自然胶片颗粒、令人惊叹的微观细节、真实的比例、专业好莱坞电影摄影、35mm 变形镜头美学、高动态范围、震撼的视觉叙事、清晰的 4K 超高清画质，无文字、无 Logo、无水印、无人工合成的 CGI 感、无卡通风格。 核心视觉元素：巨型火车 + 坍塌桥梁 + 海洋风暴 + 闪电 + 微小的人类剪影 = 在同一画面中呈现出规模感、危险感、神秘感与电影叙事。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "变量只有一个「主角」——换成卡车、飞艇或驼队，这套「巨物 + 极端天气 + 断桥」都成立。",
    },
    {
        "id": "scene-edo-ukiyoe",
        "title": "江户浮世绘 · 涩谷路口",
        "summary": "木版画把涩谷的屏幕、地铁和摩天楼全换成了发光卷轴、木蜈蚣和木塔。",
        "category": "场景",
        "style": "艺术",
        "kind": "image",
        "tags": ["场景/都市", "技法/浮世绘", "风格/艺术"],
        "image": "scene-edo-ukiyoe.png",
        "aspect": "3:4",
        "params": {"width": 1152, "height": 1536},
        "model": "krea2",
        "origin": "灵感市集 / nexra-ai-image-prompts / src:nexra-ai-image-prompts:ym-811",
        "prompt": (
            "A Japanese Edo-period Ukiyo-e woodblock print. The overall feeling is a surreal collaboration between masters like Hokusai and Hiroshige, reimagining modern technology through an ancient lens. **The scene:** a busy Shibuya scramble crossing **Edo transformation logic:** Characters wear Edo-era kimono but perform modern actions. All technology is transformed into surreal Edo equivalents: * Smartphones are glowing, illustrated paper scrolls being read intently. * Metro stations and trains are giant articulated wooden centipede carriages shuffling through crowds. * Skyscrapers are reimagined as endless, towering wooden pagodas reaching into dramatic clouds. * Robots and mecha appear as giant, armored woodblock golems. The composition uses a flattened perspective with large, bold, hand-carved ink outlines. The background features heavily stylized Ukiyo-e wave patterns and dramatic, swirling clouds, with a distant Mt. Fuji visible on the horizon. The image must look like a physical print, not a digital painting. * Texture: strong visible wood grain texture and rough paper fibers throughout the piece. * Printing imperfections: pigment bleeding is evident. Simulate hand-pressed plates with slight color misalignment for authenticity. * Color palette: strictly limited to traditional mineral pigments, with dominant use of Prussian blue, vermilion red, and muted yellow ochre. * Lighting: soft, flat, shadow-free lighting with no digital gradients. Aspect ratio is 3:4 vertical poster. Include vertical Japanese calligraphy describing the scene and a traditional red artist seal stamp in a corner."
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "整套方法只有一条：把现代物件逐个做江户化映射（手机→卷轴、地铁→木蜈蚣）。换成都市场景一样成立。",
    },
    {
        "id": "scene-storefront-night",
        "title": "便利店门口 · 夏夜十点",
        "summary": "三四个年轻人靠在便利店门口聊天，门里透出的白光把地面照得发湿。",
        "category": "场景",
        "style": "纪实",
        "kind": "image",
        "tags": ["场景/街景", "光线/夜灯", "风格/纪实"],
        "image": "scene-storefront-night.png",
        "aspect": "3:4",
        "params": {"width": 1152, "height": 1536},
        "model": "krea2",
        "origin": "灵感市集 / awesome-gpt-image / src:awesome-gpt-image:8e9cde4bf39aa361",
        "prompt": (
            "在夏夜晚上 10 点的便利店门口，生成一张超写实的城市街头多人合影。3 到 4 个年轻人在门口短暂聊天，有人拿着饮料，有人坐在室外塑料椅上，有人站着看手机。玻璃门窗内透出明亮白光，外面有暖黄色路灯和远处汽车车灯。人物穿着日常服装：T 恤、衬衫、短裤、牛仔裤、运动鞋。不要网红造型。面部和姿态必须像真实路人，不能过度精修。环境中必须包含真实便利店元素：冰柜贴纸、促销海报、垃圾桶、门口地垫、玻璃反光、路边共享单车、地面上的饮料瓶水珠。整张图应像摄影师在城市里抓拍到的真实生活切片。重点测试自然的多人互动、夜间便利店光线、玻璃反射，以及普通人的生活氛围还原。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "「不要网红造型、面部不能过度精修」是这张图不像 AI 的全部原因，删了就变商业图。",
    },
    {
        "id": "portrait-shrine-showa",
        "title": "神社斑马线 · 昭和复古",
        "summary": "齐刘海短发配灰蓝碎花裙，站在朱红鸟居前的斑马线上，色调褪得像旧相纸。",
        "category": "人物",
        "style": "纪实",
        "kind": "image",
        "tags": ["人物/全身", "风格/复古胶片", "场景/神社"],
        "image": "portrait-shrine-showa.png",
        "aspect": "4:5",
        "params": {"width": 1024, "height": 1280},
        "model": "krea2",
        "origin": "灵感市集 / youmind-gpt-image-2 / src:youmind-gpt-image-2:cb4926abc3f51ef5",
        "prompt": (
            "一幅东亚年轻女性的竖版人像，她留着深色齐刘海短发波波头，站在户外一座传统日本神社前。她身穿一件灰蓝色复古风碎花中长连衣裙，配有彼得潘领、短袖和纽扣式上衣设计。她的神情忧郁而疏离，目光微微偏离镜头，双手轻轻交握于腰前。背景是朱红色的神社建筑（鸟居与塔顶）和石灯笼，呈现出虚化的失焦效果。她脚下的地面可见人行横道的白色斑马线。整幅画面带有浓郁的昭和时代复古美学风格，以温暖褪色的胶片色调为特征，颗粒感明显，边缘有漏光效果，并带有老式即时摄影特有的划痕质感。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "「漏光 + 划痕 + 明显颗粒」三件套一加，任何现代人像都能压回复古胶片。",
    },
    {
        "id": "portrait-bedroom-selfie",
        "title": "卧室自拍 · 奶油粉",
        "summary": "粉色吊带配奶油针织开衫，手肘撑在床上，手机近距视角，皮肤纹理全留着。",
        "category": "人物",
        "style": "写真",
        "kind": "image",
        "tags": ["人物/自拍", "色调/奶油粉", "质感/真实皮肤"],
        "image": "portrait-bedroom-selfie.png",
        "aspect": "1:1",
        "params": {"width": 1024, "height": 1024},
        "model": "krea2",
        "origin": "灵感市集 / youmind-gpt-image-2 / src:youmind-gpt-image-2:f812889dfbfaea11",
        "prompt": (
            "【整体风格】 1:1 正方形构图，单幅独立画面，超写实韩系成年女性室内人像摄影，温柔甜美的少女感，奶油粉色调，逼真的近距离手机自拍视角，柔和自然光，轻微柔焦效果，保留真实摄影的质感。 【面部特征】 一位 23 至 25 岁的漂亮东亚成年女性，精致小巧的鹅蛋脸，下颌线条柔和流畅，下巴圆润小巧，皮肤清透细腻、呈现冷白皮质感。 明亮清澈的深棕色圆杏眼，自然双眼皮，饱满柔和的卧蚕，睫毛纤长卷翘，眼妆为淡雅的浅粉棕色。 鼻梁纤细挺直，鼻头小巧，双颊带有明显但过渡自然的蜜桃粉色腮红。 双唇柔软饱满，呈樱花玫瑰粉色，带有水润精致的玻璃唇光泽。 嘴唇自然微张，眼神温柔直视镜头，神态恬静甜美、略带慵懒感，保留真实的皮肤细微纹理。 【发型 - 核心】 极其浓密蓬松的深黑茶色及腰长发，泛着自然的深巧克力棕光泽。 头顶自然蓬松，采用中分发型，额头留有轻盈凌乱的空气碎刘海。 两侧长发自然垂落于肩头与胸前，带有柔和宽松的大弧度波浪卷。 几缕细碎发丝自然散落在额头与脸颊旁，头发层次丰富，保留根根分明的真实发丝与自然凌乱感。 【服装与首饰】 身穿浅樱花粉色细吊带背心，柔软的棉质弹力面料，简约的圆弧领口。 外搭一件奶油白色宽松针织开衫，质地细腻柔软，前襟自然敞开，长袖微微盖住手腕。 佩戴小巧的白色珍珠耳环和极细的银色锁骨链。 【人物姿态】 人物坐在卧室床沿，上半身自然微微前倾，身体正面朝向镜头。 头部轻轻歪斜，下巴微收，双眼直视镜头。 画面左侧的手抬起放在发侧，手指自然弯曲，轻轻整理耳畔的长发。 另一只手轻托脸颊，手掌自然贴合下颌线，手指柔和舒展。 双手姿态放松自然，营造出温柔亲昵的自拍氛围。 【背景环境】 温馨简约的粉色调卧室，人物身后是一张铺着浅樱花粉色床单的大床，搭配粉色枕头与奶油白色床品。 背景为浅粉米色墙面与简约床头板，整体环境柔和、干净、舒适。 【镜头与光影】 1:1 正方形画幅，等效 35 至 50mm 镜头，近距离胸部以上的半身特写，平视视角（与眼睛齐高）。 人物面部位于画面中央，头顶贴近画面上边缘，双手自然环绕脸颊进行构图。 柔和的冷白色正面补光均匀照亮面部、嘴唇与双手，肤色清透自然。 背景保留淡淡的暖粉色环境光，形成柔和的冷暖对比。 低饱和度的奶油粉色调，细腻真实的肤质，高光柔和，带有轻微的相机颗粒感，不过度磨皮，不过度锐化。 【反向提示词】 动漫，插画，3D 渲染，CG 假脸，塑料皮肤，过度磨皮，眼睛异常大，下巴过尖，五官错位，假发套，头发结块毛躁，僵硬的卷发，多余的手指，手掌畸形，手腕扭曲，身体比例失调，衣物穿模，严重过曝，强 HDR，过度锐化，明显的 AI 感，文字，水印，LOGO，拼贴画。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "这类提示词真正可复用的是「视角 + 光线 + 皮肤」三段，人物描述整段换掉照样出片。",
    },
    {
        "id": "portrait-livingroom-soft",
        "title": "客厅柔光 · 冰蓝针织",
        "summary": "一字肩马海毛滑下一侧肩膀，坐在奶油白沙发上，冷白皮被灰蓝调压住。",
        "category": "人物",
        "style": "写真",
        "kind": "image",
        "tags": ["人物/半身", "光线/柔光", "色调/低饱和"],
        "image": "portrait-livingroom-soft.png",
        "aspect": "1:1",
        "params": {"width": 1024, "height": 1024},
        "model": "krea2",
        "origin": "灵感市集 / youmind-gpt-image-2 / src:youmind-gpt-image-2:55359b34b4381e46",
        "prompt": (
            "[整体风格] 1:1 正方形构图，单一独立场景，超写实韩式成年女性室内人像摄影，清冷温柔气质，奶油白现代客厅，柔和自然补光，低饱和灰蓝色调，真实相机质感，轻微自然柔焦。 [面部特征] 一位 23-25 岁的绝美东亚成年女性，精致小巧的鹅蛋脸，下颌线柔和流畅，下巴圆润小巧，清透冷白瓷肌，浅桃粉色腮红。 明亮清澈的深棕色杏眼，自然双眼皮，精致的卧蚕，纤长卷翘的睫毛，微微上挑的眼线，鼻梁纤细挺直。 饱满柔软的玫瑰豆沙粉水润双唇，嘴唇自然微张，嘴角微微上扬，眼神温柔直视镜头，保留细腻真实的皮肤纹理。 [发型 - 核心] 极浓密顺滑的乌黑及腰长发，呈现自然的深黑茶色光泽，头顶蓬松，侧分发型，发根具有真实的空气感。 长发以顺直为主，发尾带有轻微的自然弧度，披散在双肩与胸前两侧。 额前有几缕细碎发丝自然垂落，右耳（画面右侧）上方佩戴精致的银色水晶花朵发夹，头发自然别在耳后。 发丝根根分明，光泽柔和，避免假发质感。 [服装与配饰] 身穿浅冰灰蓝色一字肩毛绒针织衫，柔软蓬松的马海毛材质，细腻的针织纹理，宽松的不对称领口自然滑落，露出右肩（画面右侧）与锁骨。 长袖设计，袖口宽松柔软，带有自然褶皱。 佩戴白色珍珠耳钉与精致的银色水晶细手链。 [姿势] 人物坐在奶油白沙发上，身体微微转向镜头，上半身自然前倾。 头部轻轻偏向画面左侧（观众视角左侧），下巴微收。 左手（画面左侧）轻托下巴，手指自然弯曲；另一只手抬至肩旁，轻轻握住一束乌黑长发。 双肩放松，姿态自然优雅，目光清冷而温柔。 [背景与光影] 现代简约的奶油白客厅，身后是柔软的米色布艺沙发，浅米色墙面，右上角有柔和的暖黄色灯光。 柔和的冷白正面补光照亮面部，肌肤呈现清透的冷白色，背景保留温暖柔和的环境光。 等效 50mm 人像镜头，近距离半身构图，人物居中，面部清晰，背景轻微自然虚化。 真实摄影曝光，发丝细腻，眼神清澈，肤质柔和，带有轻微自然颗粒感，无明显 AI 生成痕迹。 [负面提示词] 动漫，插画，3D 渲染，CG 假脸，塑料皮肤，过度磨皮，夸张大眼，尖锐下巴，五官错位，假发，头发结块，发丝僵硬，多余手指，手掌畸形，肩膀脱臼，身体比例失调，一字肩结构错误，衣物穿模，过度锐化，强 HDR，严重过曝，明显 AI 感，文字，水印，LOGO，拼贴画。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "想换季就把「马海毛 / 灰蓝」换成「真丝 / 暖棕」，姿势和构图一个字不用动。",
    },
    {
        "id": "portrait-boat-race",
        "title": "赛艇看台 · 日系外景",
        "summary": "灰蓝裹身裙配及膝长靴，手里举着门票站在栏杆边，背后是阳光下的赛艇水面。",
        "category": "人物",
        "style": "写真",
        "kind": "image",
        "tags": ["人物/全身", "场景/户外", "光线/日光"],
        "image": "portrait-boat-race.png",
        "aspect": "4:5",
        "params": {"width": 1024, "height": 1280},
        "model": "krea2",
        "origin": "灵感市集 / youmind-gpt-image-2 / src:youmind-gpt-image-2:e4b0baa3b614e7ac",
        "prompt": (
            "一张照片级真实的中景图像，画面中一位美丽的日本年轻女子站在赛艇比赛场地。她留着带刘海的棕色长波浪卷发，身穿一件时尚的灰蓝色裹身裙，裙摆带有褶皱设计，腰间系着一条绑带。她脚踩黑色及膝皮靴，左肩挎着一个带金色链条肩带的黑色菱格纹小手袋。她右手举着一张白色门票，上面写着“BOAT RACE”和一些日文，同时对着镜头温柔微笑。她的左臂随意地搭在金属栏杆上。背景是阳光明媚的户外场景，一块大屏幕上显示着“BOAT RACE”和比赛成绩，远处的水面上有赛艇正在竞速，看台上的观众则呈现虚化效果。她左侧的栏杆上有一块蓝色标牌，上面写着“A-3”。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "手里那张票、栏杆上的 A-3 牌都是「现场感」的来源——小道具比背景更管用。",
    },
    {
        "id": "fashion-lakeside-couture",
        "title": "湖畔红花 · 祖母绿大衣",
        "summary": "一整片暗红玫瑰压住画面左侧，绿大衣配象牙白缎裙，人没有笑。",
        "category": "服装",
        "style": "时尚",
        "kind": "image",
        "tags": ["服装/大衣", "场景/湖畔", "风格/时装大片"],
        "image": "fashion-lakeside-couture.png",
        "aspect": "9:16",
        "params": {"width": 1080, "height": 1920},
        "model": "krea2",
        "origin": "灵感市集 / youmind-nano-banana-pro / src:youmind-nano-banana-pro:60f0758ce97df1b2",
        "prompt": (
            "创作一组竖版高级时装大片，场景设在宁静湖畔或波光粼粼的水面旁的一张户外正式餐桌边。在清透的定向自然光下拍摄，让层层叠叠的红色花朵以不同景深环绕主体。画面中是一位成年女性，坐在铺着象牙白桌布的长桌旁，取景范围大致从膝盖以上至头顶上方。构图保持不对称：左侧由一大片深红色的花丛占据主导，同时在前景下方、极贴近镜头的位置再安排几朵虚化的红花，让它们部分遮挡住桌面与人物下半身。女性身后需留出足够的背景空间，呈现出柔和失焦的水面、墨绿色的枝叶以及色调柔和的秋日树木，但切忌将画面拍成纯粹的风景人像照。 姿态的核心在于“静”，而非正在用餐的动态。让她的一只手肘自然地搭在桌沿，同侧的手掌托住脸颊与下颌处。手腕保持放松，不要刻意摆出娇柔的姿态。另一只手臂自然垂于身侧，或松松地搭在腿上。上半身挺直，但重心微微落在一侧臀部上，双肩高低错落、自然松弛。面部仅略微转向镜头，目光则轻轻越过镜头望向别处。神情要克制、疏离，甚至带着一丝不易察觉的不耐烦，绝不能是浪漫、微笑或梦幻的感觉。双唇自然放松，但要用浓郁的深红色唇妆勾勒出清晰的轮廓。 为她穿上一件宽大的祖母绿长款大衣，搭配宽阔的翻领和挺括的肩部，面料呈现厚实的哑光羊毛或羊绒质感。大衣自然敞开，厚重地裹在手臂与身体两侧，不要显得过于修身贴合。内搭一件垂坠感十足的象牙白真丝缎面连衣裙，领口轻柔堆叠，长裙在交叠的双腿上铺展成宽阔而富有光泽的褶皱。大衣负责吸收光线，裙装则捕捉绵长柔和的高光，两者形成鲜明的材质对比。 发型打理得光洁服帖、深色且紧贴头部，分出精准深邃的侧分线，向后收拢成紧致的低发髻或光滑的低盘发，确保面部、颈部和耳饰完全不被遮挡。佩戴超大号的水晶或密镶吊坠耳环，造型由两个上下叠放的椭圆形或水滴形构成，分量感十足，即使在深色大衣与暗色头发的映衬下依然醒目。其余首饰尽量精简或不戴，让这对耳环成为脸庞附近唯一锐利闪耀的金属光泽。 花艺部分用深红色的玫瑰、康乃馨、洋毛茛及类似的重瓣花朵密集组合而成，避免使用单一重复的花材。花朵大小错落，花瓣形状无需完美，偶尔露出几根墨绿色的花茎或叶片。整片红色花丛要浓郁饱满、富有层次，而不是明艳的大红或婚礼上常见的浅粉色。 餐桌细节务必克制：一块带有纹理的象牙白桌布，一两只剔透的手工切割水晶杯，低调的银质餐具，或许还可以放几个不起眼的餐盘，让它们半掩在花丛之中。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "「神情克制、甚至有点不耐烦」是时装大片和游客照的分界线，别写微笑。",
    },
    {
        "id": "fashion-urban-birds",
        "title": "飞鸟街头 · 全白造型",
        "summary": "全白牛仔套装靠在水泥墙上，蓝金刚鹦鹉和虚化的鸟群从画面里穿过去。",
        "category": "服装",
        "style": "时尚",
        "kind": "image",
        "tags": ["服装/街头", "元素/飞鸟", "风格/时尚"],
        "image": "fashion-urban-birds.png",
        "aspect": "2:3",
        "params": {"width": 1024, "height": 1536},
        "model": "krea2",
        "origin": "灵感市集 / freestylefly-gpt-image-2 / src:freestylefly-gpt-image-2:48ce32e8ec774159",
        "prompt": (
            "A stylish cinematic portrait of a confident young woman leaning casually against a textured urban concrete wall, surrounded by vibrant flying birds including blue macaws, white seagulls, and a colorful hummingbird. Black graffiti-style bird silhouettes painted on the wall create an artistic street-art vibe. She is wearing a trendy all-white outfit — oversized denim jacket, fitted graphic tee, skinny jeans, and black sneakers. Soft natural daylight, realistic shadows, ultra-detailed fashion photography, urban luxury aesthetic, sharp facial features, glossy hair, high-end editorial style, dynamic composition, photorealistic, depth of field, 8K quality."
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "墙上的鸟剪影加空中的真鸟是同一套母题，用两层「鸟」把人物夹在中间。",
    },
    {
        "id": "portrait-charcoal-pensive",
        "title": "炭笔肖像 · 侧光沉思",
        "summary": "手撑着头侧看镜头，背景被炭笔颗粒吃掉，只剩颧骨和手背的高光。",
        "category": "人物",
        "style": "艺术",
        "kind": "image",
        "tags": ["人物/肖像", "技法/炭笔", "光线/明暗对照"],
        "image": "portrait-charcoal-pensive.png",
        "aspect": "2:3",
        "params": {"width": 1024, "height": 1536},
        "model": "krea2",
        "origin": "灵感市集 / nexra-ai-image-prompts / src:nexra-ai-image-prompts:ym-18254",
        "prompt": (
            "A hyper-realistic charcoal and graphite portrait of a handsome man with thick, dark curly hair. He is leaning his head against his hand in a pensive, intense pose. Use deep chiaroscuro lighting to create dramatic highlights on his face and forearm, with the background dissolving into heavy, textured black charcoal strokes. Every detail is meticulously rendered: the individual curls of his hair, the subtle stubble on his jaw, and the reflective moisture in his eyes. The style should feel like a traditional fine-art sketch on textured paper, featuring visible cross-hatching and blended smudges for depth. Monochrome, high contrast, moody, and cinematic."
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "「charcoal and graphite」决定质感，换成 oil painting 立刻变古典油画。",
    },
    {
        "id": "prop-miniature-apple",
        "title": "微缩苹果店 · 街角模型",
        "summary": "一栋做成苹果包装盒的两层小店，玻璃窗里灯全亮着，门口小人只有指甲盖高。",
        "category": "道具",
        "style": "艺术",
        "kind": "image",
        "tags": ["道具/微缩", "题材/建筑", "风格/治愈"],
        "image": "prop-miniature-apple.png",
        "aspect": "2:3",
        "params": {"width": 1024, "height": 1536},
        "model": "krea2",
        "origin": "灵感市集 / awesome-gpt4o-image-prompts / src:awesome-gpt4o-image-prompts:a7a46286e2d38ecb",
        "prompt": (
            "A whimsical miniature Apple Store, designed to look like a giant Apple product box, complete with the iconic Apple logo and intricate details. The two-story building features large glass windows that clearly showcase a modern and high-end interior: minimalist display tables, bright and gentle lighting, and staff members assisting customers. On the street, adorable little figurines are strolling or relaxing, with benches, street lamps, and potted plants arranged around them, creating a charming corner of the city. The entire scene adopts an urban miniature landscape style, rich in detail and realism, with soft lighting that evokes a pleasant and relaxing afternoon atmosphere."
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "「包装盒外形 + 真实内部 + 微缩街道」三层结构，换成任何品牌的门店都成立。",
    },
    {
        "id": "fashion-fried-chicken-ad",
        "title": "炸鸡广告 · 暖调美食人像",
        "summary": "米色针织衫的女孩举着鸡腿闭上单眼，前景一整盘炸鸡的酥皮屑都在反光。",
        "category": "人物",
        "style": "电影感",
        "kind": "image",
        "tags": ["人物/美食", "光线/暖钨丝", "风格/广告"],
        "image": "fashion-fried-chicken-ad.png",
        "aspect": "4:5",
        "params": {"width": 1024, "height": 1280},
        "model": "krea2",
        "origin": "灵感市集 / youmind-gpt-image-2 / src:youmind-gpt-image-2:162a157987fb081c",
        "prompt": (
            "GOLDEN CRUNCH | 终极美食影院。 创作一支超写实、世界级的电影感美食广告：一位年轻貌美的女子坐在灯光温馨优雅的现代餐厅里，她五官自然灵动，一头柔和的棕色微卷长发，身穿质感高级的米色针织毛衣，尽显舒适惬意。定格那令人无法抗拒的瞬间——她将一块金黄酥脆的炸鸡腿缓缓送向微启的双唇，神情中满是发自内心的兴奋与期待。前景处，一只奢华的白色陶瓷餐盘堆满了刚出锅的炸鸡，外皮粗犷酥脆、细节纤毫毕现，呈现出浓郁的金琥珀色泽，酥皮轻薄如雪片般剥落，表面还泛着淡淡的天然油脂光泽。 **电影级画质：** 使用 ARRI Alexa 65 搭配 85mm 电影人像镜头拍摄，浅景深，精准对焦于女子的面部与作为视觉焦点的炸鸡，呈现奶油般柔滑的光学散景；采用考究的暖调钨丝实景光、柔和的方向性主光，以及勾勒发丝的精致轮廓光；肌肤毛孔自然真实，双手逼真，手指结构准确，双眼灵动传神，材质纹理栩栩如生。"
        ),
        "negative": (
            "低质量，模糊，噪点，畸变，水印，文字乱码，多余手指，畸形手，塑料感皮肤，过度磨皮，五官崩坏，画面过曝"
        ),
        "tip": "美食镜头靠「酥皮屑 + 油脂反光 + 浅景深」三件事，人脸只是配菜也是主菜。",
    },
]

_BY_ID = {item["id"]: item for item in ITEMS}


# --------------------------------------------------------------------------- 状态

def _read_state() -> dict:
    """收藏 / 已入库状态。按 mtime 缓存，多进程同时改也不会读到半个 JSON。"""
    try:
        mtime = STATE_FILE.stat().st_mtime
    except OSError:
        return {"favorites": {}, "collected": {}}
    if mtime == _STATE_CACHE["mtime"]:
        return _STATE_CACHE["data"]
    data = {"favorites": {}, "collected": {}}
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if isinstance(raw.get("favorites"), dict):
                data["favorites"] = {str(k): v for k, v in raw["favorites"].items()}
            if isinstance(raw.get("collected"), dict):
                data["collected"] = {str(k): v for k, v in raw["collected"].items()}
    except (OSError, ValueError):
        pass
    _STATE_CACHE["mtime"] = mtime
    _STATE_CACHE["data"] = data
    return data


def _write_state(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)
    try:
        _STATE_CACHE["mtime"] = STATE_FILE.stat().st_mtime
    except OSError:
        _STATE_CACHE["mtime"] = -1.0
    _STATE_CACHE["data"] = data


def _image_url(item: dict) -> str:
    return f"/assets/output/inspiration/{item['image']}"


def _decorate(item: dict, state: dict) -> dict:
    out = dict(item)
    out["image_url"] = _image_url(item)
    out["has_image"] = (IMAGE_DIR / item["image"]).is_file()
    out["source"] = "local"
    out["source_name"] = "精选"
    out["remote"] = False
    out["favorite"] = item["id"] in (state.get("favorites") or {})
    collected = (state.get("collected") or {}).get(item["id"]) or {}
    out["asset_id"] = collected.get("asset_id") or ""
    out["collected"] = bool(out["asset_id"])
    out["collected_at"] = collected.get("at") or 0
    return out


# --------------------------------------------------------------------------- 查询

def _remote_rows(source_id: str, state: dict) -> list[dict]:
    """某个远端来源的全部条目（已带上收藏 / 入库状态）。

    远端来源失败时返回空表而不是抛：市集里一个源挂了不该让整个 tab 报错，
    卡片区空着、来源条上标红，用户还能切回精选。
    """
    favorites = state.get("favorites") or {}
    collected = state.get("collected") or {}
    try:
        items = prompt_sources.source_items(source_id)
    except KeyError:
        return []
    return [prompt_sources.decorate(item, favorites, collected) for item in items]


def _matches(row: dict, keyword: str, want_cat: str, want_style: str,
             want_tag: str, favorite: Optional[bool]) -> bool:
    if want_cat and row.get("category") != want_cat:
        return False
    if want_style and row.get("style") != want_style:
        return False
    if want_tag and not any(t == want_tag or t.startswith(want_tag + "/")
                            for t in row.get("tags") or []):
        return False
    if favorite is True and not row.get("favorite"):
        return False
    if keyword:
        haystack = " ".join([
            str(row.get("title") or ""), str(row.get("summary") or ""),
            str(row.get("prompt") or ""), " ".join(row.get("tags") or []),
        ]).lower()
        if keyword not in haystack:
            return False
    return True


def list_items(q: str = "", category: str = "", style: str = "", tag: str = "",
               favorite: Optional[bool] = None, source: str = "",
               limit: int = 0, offset: int = 0) -> dict:
    """source 为空 = 本地精选；`all` = 精选 + 所有已启用来源；其余按来源 id 取。

    远端来源动辄几百上千条，一律分页（默认 120 条一页），并要求前端传 limit：
    一次性把 1700 条丢给浏览器，首屏会明显卡住，滚动也没意义。
    """
    state = _read_state()
    keyword = str(q or "").strip().lower()
    want_cat = str(category or "").strip()
    want_style = str(style or "").strip()
    want_tag = str(tag or "").strip()
    want_source = str(source or "").strip()

    if want_source and want_source != "local":
        if want_source == "all":
            rows = [_decorate(item, state) for item in ITEMS]
            for src in prompt_sources.all_sources():
                if src["enabled"]:
                    rows.extend(_remote_rows(src["id"], state))
        else:
            target = prompt_sources.get_source(want_source)
            rows = [] if (target and not target["enabled"]) else _remote_rows(want_source, state)
        rows = [row for row in rows
                if _matches(row, keyword, want_cat, want_style, want_tag, favorite)]
        total = len(rows)
        start = max(0, int(offset or 0))
        size = int(limit or 0) or 120
        return {
            "items": rows[start:start + size], "total": total, "offset": start,
            "limit": size, "source": want_source,
            "has_more": start + size < total,
        }

    rows = [
        _decorate(item, state) for item in ITEMS
        if _matches(_decorate(item, state), keyword, want_cat, want_style, want_tag, favorite)
    ]
    # 收藏优先（同一维度内保持人工排的顺序），让「我挑过的」浮到前面
    rows.sort(key=lambda row: (0 if row["favorite"] else 1, ITEMS.index(_BY_ID[row["id"]])))
    return {"items": rows, "total": len(rows), "offset": 0, "limit": len(rows),
            "source": "local", "has_more": False}


def _resolve(item_id: str) -> tuple[str, dict]:
    """本地 id 直接查表；`src:<来源>:<上游 id>` 走远端来源表。"""
    key = str(item_id or "")
    if key in _BY_ID:
        return "local", _BY_ID[key]
    if key.startswith("src:"):
        parts = key.split(":", 2)
        if len(parts) == 3 and parts[1]:
            try:
                items = prompt_sources.source_items(parts[1])
            except KeyError:
                items = []
            for row in items:
                if row["id"] == key:
                    return "remote", row
    raise KeyError(key)


def get_item(item_id: str) -> dict:
    kind, item = _resolve(item_id)
    state = _read_state()
    if kind == "remote":
        out = prompt_sources.decorate(item, state.get("favorites") or {},
                                      state.get("collected") or {})
    else:
        out = _decorate(item, state)
    return _heal_collected(item_id, out)


def _heal_collected(item_id: str, out: dict) -> dict:
    """资产被彻底删除后，市集不该还挂着「已入库」。

     入库标记在 inspiration_state.json，资产本体在 SQLite。用户在资产库点
    「彻底删除」之后两边就不同步了：市集显示已入库，点「在资产库打开」却 404。
     这里在详情这一层自愈一次；列表不查（1700 条每条查库扛不住），点开即修正。
    """
    asset_id = str(out.get("asset_id") or "")
    if not asset_id or assets.get_asset(asset_id):
        return out
    with LOCK:
        state = _read_state()
        collected = dict(state.get("collected") or {})
        if collected.pop(item_id, None) is not None:
            state["collected"] = collected
            _write_state(state)
    out["asset_id"] = ""
    out["collected"] = False
    out["collected_at"] = 0
    return out


def facets(source: str = "") -> dict:
    """来源为空 = 本地精选的分面；选了远端来源就只有分类（它没有风格轴）。"""
    state = _read_state()
    want_source = str(source or "").strip()
    if want_source and want_source != "local":
        if want_source == "all":
            rows = [_decorate(item, state) for item in ITEMS]
            for src in prompt_sources.all_sources():
                if src["enabled"]:
                    rows.extend(_remote_rows(src["id"], state))
        else:
            target = prompt_sources.get_source(want_source)
            rows = [] if (target and not target["enabled"]) else _remote_rows(want_source, state)
        cats: dict[str, int] = {}
        for row in rows:
            name = row.get("category") or "其他"
            cats[name] = cats.get(name, 0) + 1
        return {
            "total": len(rows),
            "favorites": sum(1 for row in rows if row.get("favorite")),
            "collected": sum(1 for row in rows if row.get("collected")),
            "categories": [{"name": name, "count": count}
                           for name, count in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))],
            "styles": [], "tags": [], "source": want_source,
        }

    cats: dict[str, int] = {}
    styles: dict[str, int] = {}
    tags: dict[str, int] = {}
    for item in ITEMS:
        cats[item["category"]] = cats.get(item["category"], 0) + 1
        if item.get("style"):
            styles[item["style"]] = styles.get(item["style"], 0) + 1
        for tag in item.get("tags") or []:
            # 父级也计数：筛「人物」能带出「人物/人像」「人物/仕女」
            parts = tag.split("/")
            for index in range(1, len(parts) + 1):
                node = "/".join(parts[:index])
                tags[node] = tags.get(node, 0) + 1
    return {
        "total": len(ITEMS),
        "favorites": len(state.get("favorites") or {}),
        "collected": len(state.get("collected") or {}),
        "categories": [{"name": name, "count": count}
                       for name, count in sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))],
        "styles": [{"name": name, "count": count}
                   for name, count in sorted(styles.items(), key=lambda kv: (-kv[1], kv[0]))],
        "tags": [{"tag": tag, "label": tag.rsplit("/", 1)[-1], "count": count}
                 for tag, count in sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))][:40],
        "source": "local",
    }


def set_favorite(item_id: str, value: Optional[bool] = None) -> dict:
    kind, item = _resolve(item_id)
    with LOCK:
        state = _read_state()
        favorites = dict(state.get("favorites") or {})
        now = int(time.time() * 1000)
        next_value = (item_id not in favorites) if value is None else bool(value)
        if next_value:
            favorites[item_id] = now
        else:
            favorites.pop(item_id, None)
        state["favorites"] = favorites
        _write_state(state)
    return get_item(item_id)


def _copy_into_library(source: Path, item_id: str) -> Path:
    """入库前先复制一份到 _library：市集源图不能成为资产本体。"""
    target_dir = config.LIBRARY_DIR / time.strftime("%Y-%m")
    target_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9._-]", "-", item_id.replace("src:", "").replace(":", "-"))[:60]
    owned = target_dir / f"inspiration-{slug}{source.suffix or '.png'}"
    if not owned.is_file() or owned.stat().st_size != source.stat().st_size:
        shutil.copy2(source, owned)
    return owned


def collect(item_id: str) -> dict:
    """把条目收进资产库：一条 DB 记录 + 提示词 / 标签 / 生成参数。

    本地条目复制 `assets/output/inspiration/` 那张示例图；远端条目按需下载封面
    （不跑模型、不生成图），下载失败就明确报错，让用户先复制提示词。
    复制后按 item id 命名，同一张图重复收只会命中 sha1 去重。
    """
    kind, item = _resolve(item_id)
    if kind == "remote":
        if not item.get("cover"):
            raise FileNotFoundError("这条来源没有封面图")
        try:
            source = prompt_sources.cover_file(item["cover"])
        except ValueError as exc:
            raise ValueError(f"封面图拉不下来（{exc}），可以先复制提示词") from exc
    else:
        source = IMAGE_DIR / item["image"]
        if not source.is_file():
            raise FileNotFoundError(str(source))

    owned = _copy_into_library(source, item_id)
    tags = list(item.get("tags") or []) + ["灵感市集", f"灵感/{item['id']}"]
    if kind == "remote":
        tags.append(f"来源/{item.get('source_name') or item.get('source')}")
    asset = assets.capture({
        "path": str(owned),
        "name": f"{item['title']}（灵感）",
        "prompt": item.get("prompt") or "",
        "tags": tags,
        "source": "inspiration",
        "gen": {
            "kind": item.get("kind") or "image",
            "model": item.get("model_hint") or item.get("model") or "",
            "width": (item.get("params") or {}).get("width"),
            "height": (item.get("params") or {}).get("height"),
            "aspect_ratio": item.get("aspect") or "",
        },
    })
    with LOCK:
        state = _read_state()
        collected = dict(state.get("collected") or {})
        collected[item_id] = {"asset_id": asset["id"], "at": int(time.time() * 1000)}
        state["collected"] = collected
        _write_state(state)
    return {"asset": asset, "item": get_item(item_id)}


def prompt_pack(item_id: str) -> dict:
    """复刻用的最小载荷：提示词 / 负面词 / 推荐尺寸 / 模型偏好。

    远端来源没有负面词与尺寸（上游就没这两个字段），这里留空而不是编一个默认值 ——
    生图页拿到空值会走模型自己的默认，比塞 1024×1024 更接近作者原意。
    """
    kind, item = _resolve(item_id)
    params = dict(item.get("params") or {})
    return {
        "id": item["id"],
        "title": item.get("title") or "",
        "prompt": item.get("prompt") or "",
        "negative_prompt": item.get("negative") or "",
        "params": params,
        "aspect": item.get("aspect") or "",
        "model_hint": item.get("model") or "",
        "image_url": (prompt_sources.cover_url(item.get("cover") or "")
                      if kind == "remote" else _image_url(item)),
        "tags": list(item.get("tags") or []),
        "source": item.get("source") or "local",
        "source_name": item.get("source_name") or "精选",
        "source_url": item.get("source_url") or "",
        "author": item.get("author") or "",
        "remote": kind == "remote",
    }


def image_file(item_id: str) -> Path:
    """条目的本地成片文件。远端条目会在这时把封面下载下来（缓存复用）。"""
    kind, item = _resolve(item_id)
    if kind == "remote":
        if not item.get("cover"):
            raise FileNotFoundError("这条来源没有封面图")
        try:
            return prompt_sources.cover_file(item["cover"])
        except ValueError as exc:
            raise FileNotFoundError(str(exc)) from exc
    path = IMAGE_DIR / item["image"]
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return path


def forget_source(source_id: str) -> dict:
    """删掉自定义来源后清掉它留下的收藏 / 入库标记。

    不清的话 `data/inspiration_state.json` 会攒一堆指向已不存在条目的 id，
    页面上「已收藏 N」永远比实际多。
    """
    prefix = f"src:{source_id}:"
    removed = 0
    with LOCK:
        state = _read_state()
        changed = False
        for key in ("favorites", "collected"):
            rows = dict(state.get(key) or {})
            stale = [k for k in rows if k.startswith(prefix)]
            for k in stale:
                rows.pop(k, None)
            if stale:
                changed = True
                removed += len(stale)
                state[key] = rows
        if changed:
            _write_state(state)
    return {"source": source_id, "cleared": removed}


def media_url(path: Path) -> str:
    """把 output 下的落盘文件换成 /assets/output/... 的对外地址。"""
    try:
        rel = Path(path).resolve().relative_to(config.OUTPUT_DIR.resolve())
        return "/assets/output/" + rel.as_posix()
    except (ValueError, OSError):
        return ""

