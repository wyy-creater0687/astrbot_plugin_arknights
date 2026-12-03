"""Chinese display names for integrated-strategy endings.

The Skland payload only carries ending ids (``ro5_ending_1`` …); these names
come from the in-game ending list so the rogue card can show ``依律镇抚：18``
instead of ``结局 1：18``.
"""

ENDING_NAMES: dict[str, str] = {
    # 水月与深蓝之树
    "ro2_ending_1": "平凡即是喜乐",
    "ro2_ending_2": "静谧时代",
    "ro2_ending_3": "息潮的代价",
    "ro2_ending_4": "如星空般深蓝",
    # 探索者的银凇止境
    "ro3_ending_1": "越过群山",
    "ro3_ending_2": "直至冬夜降临",
    "ro3_ending_3": "自深处的一瞥",
    "ro3_ending_4": "终始",
    # 萨卡兹的无终奇语
    "ro4_ending_1": "憧憬未来",
    "ro4_ending_2": "双王记",
    "ro4_ending_3": "天使之城",
    "ro4_ending_4": "遁入阇那",
    "ro4_ending_5": "无瑕之日",
    # 岁的界园志异
    "ro5_ending_1": "依律镇抚",
    "ro5_ending_2": "长卷留痕",
    "ro5_ending_3": "黑白入玄",
    "ro5_ending_4": "无中生有",
    "ro5_ending_5": "落子无悔",
    # 沉沦者的黑流树海
    "ro6_ending_1": "强制重启",
    "ro6_ending_2": "维度重构",
    "ro6_ending_3": "纠缠，调和",
    "ro6_ending_4": "旧日重燃",
}
