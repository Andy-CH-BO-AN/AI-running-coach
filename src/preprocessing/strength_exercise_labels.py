"""Traditional Chinese labels for Garmin strength exercise keys.

Garmin exerciseSets identify a movement with ``exercises[].name`` and, when
that is empty, ``exercises[].category`` (or a set-level ``exerciseName``).
Those values are enum keys such as ``BENCH_PRESS``. Coaching copy should
receive a stable display label instead of the raw key.
"""
from __future__ import annotations

from typing import Any, Sequence


_IGNORED_KEYS = frozenset({"UNKNOWN", "NONE", "NULL", "INVALID"})

# Garmin ExerciseCategory / ExerciseName keys used by strength sessions.
_LABELS: dict[str, str] = {
    "BENCH_PRESS": "臥推",
    "BARBELL_BENCH_PRESS": "槓鈴臥推",
    "DUMBBELL_BENCH_PRESS": "啞鈴臥推",
    "INCLINE_BENCH_PRESS": "上斜臥推",
    "INCLINE_BARBELL_BENCH_PRESS": "上斜槓鈴臥推",
    "INCLINE_DUMBBELL_BENCH_PRESS": "上斜啞鈴臥推",
    "DECLINE_BENCH_PRESS": "下斜臥推",
    "CLOSE_GRIP_BARBELL_BENCH_PRESS": "窄握槓鈴臥推",
    "LATERAL_RAISE": "側平舉",
    "DUMBBELL_LATERAL_RAISE": "啞鈴側平舉",
    "CABLE_LATERAL_RAISE": "繩索側平舉",
    "SEATED_LATERAL_RAISE": "坐姿側平舉",
    "FRONT_RAISE": "前平舉",
    "REAR_LATERAL_RAISE": "反向飛鳥",
    "SEATED_REAR_LATERAL_RAISE": "坐姿反向飛鳥",
    "SHOULDER_PRESS": "肩推",
    "BARBELL_SHOULDER_PRESS": "槓鈴肩推",
    "DUMBBELL_SHOULDER_PRESS": "啞鈴肩推",
    "OVERHEAD_PRESS": "過頭推舉",
    "PUSH_PRESS": "推舉",
    "ARNOLD_PRESS": "阿諾肩推",
    "CURL": "二頭彎舉",
    "BARBELL_CURL": "槓鈴二頭彎舉",
    "DUMBBELL_CURL": "啞鈴二頭彎舉",
    "DUMBBELL_BICEPS_CURL": "啞鈴二頭彎舉",
    "BICEP_CURL": "二頭彎舉",
    "HAMMER_CURL": "鎚式彎舉",
    "PREACHER_CURL": "牧師椅彎舉",
    "ROW": "划船",
    "BARBELL_ROW": "槓鈴划船",
    "DUMBBELL_ROW": "啞鈴划船",
    "BENT_OVER_ROW": "俯身划船",
    "SEATED_CABLE_ROW": "坐姿划船",
    "INVERTED_ROW": "反向划船",
    "SINGLE_ARM_DUMBBELL_ROW": "單臂啞鈴划船",
    "SQUAT": "深蹲",
    "AIR_SQUAT": "徒手深蹲",
    "BARBELL_SQUAT": "槓鈴深蹲",
    "BACK_SQUAT": "背蹲",
    "FRONT_SQUAT": "前蹲",
    "GOBLET_SQUAT": "高腳杯深蹲",
    "OVERHEAD_SQUAT": "過頭深蹲",
    "DEADLIFT": "硬舉",
    "BARBELL_DEADLIFT": "槓鈴硬舉",
    "ROMANIAN_DEADLIFT": "羅馬尼亞硬舉",
    "SUMO_DEADLIFT": "相撲硬舉",
    "STIFF_LEG_DEADLIFT": "直腿硬舉",
    "SINGLE_LEG_DEADLIFT": "單腿硬舉",
    "LUNGE": "弓步",
    "WALKING_LUNGE": "行走弓步",
    "REVERSE_LUNGE": "反向弓步",
    "FORWARD_LUNGE": "前弓步",
    "DUMBBELL_LUNGE": "啞鈴弓步",
    "SIDE_LUNGE": "側弓步",
    "PLANK": "平板支撐",
    "SIDE_PLANK": "側平板支撐",
    "FOREARM_PLANK": "前臂平板支撐",
    "WEIGHTED_PLANK": "負重平板支撐",
    "CRUNCH": "捲腹",
    "BICYCLE_CRUNCH": "自行車式捲腹",
    "REVERSE_CRUNCH": "反向捲腹",
    "WEIGHTED_CRUNCH": "負重捲腹",
    "DEAD_BUG": "死蟲式",
    "WEIGHTED_DEAD_BUG": "負重死蟲式",
    "PUSH_UP": "伏地挺身",
    "PULL_UP": "引體向上",
    "CHIN_UP": "反手引體向上",
    "SIT_UP": "仰臥起坐",
    "GLUTE_BRIDGE": "臀橋",
    "HIP_THRUST": "臀推",
    "BIRD_DOG": "鳥狗式",
    "LEG_RAISE": "抬腿",
    "CALF_RAISE": "提踵",
    "DIP": "雙槓臂屈伸",
    "TRICEPS_EXTENSION": "三頭伸展",
    "FACE_PULL": "面拉",
    "LAT_PULLDOWN": "滑輪下拉",
    "SHRUG": "聳肩",
    "RUSSIAN_TWIST": "俄羅斯轉體",
    "MOUNTAIN_CLIMBER": "登山者",
    "BURPEE": "波比跳",
    "CAT_COW": "貓牛式",
    "CAT_COW_STRETCH": "貓牛式",
    "STRETCH_CAT_COW": "貓牛式",
    "STRETCH_PECTORAL": "胸肌伸展",
    "PECTORAL_STRETCH": "胸肌伸展",
    "CHEST_STRETCH": "胸肌伸展",
    "STRETCH_CHEST": "胸肌伸展",
    "STRETCH": "伸展",
    "CORE": "核心",
    "CARDIO": "有氧",
    "WARM_UP": "熱身",
    "TOTAL_BODY": "全身",
}

_STRETCH_PARTS: dict[str, str] = {
    "CAT_COW": "貓牛式",
    "PECTORAL": "胸肌伸展",
    "PEC": "胸肌伸展",
    "CHEST": "胸肌伸展",
    "HAMSTRING": "腿後肌伸展",
    "QUAD": "股四頭肌伸展",
    "QUADRICEPS": "股四頭肌伸展",
    "HIP": "髖部伸展",
    "HIP_FLEXOR": "髖屈肌伸展",
    "SHOULDER": "肩部伸展",
    "NECK": "頸部伸展",
    "LAT": "背闊肌伸展",
    "TRICEPS": "肱三頭伸展",
    "BICEPS": "肱二頭伸展",
    "CALF": "小腿伸展",
    "GROIN": "鼠蹊伸展",
    "PIRIFORMIS": "梨狀肌伸展",
    "LOWER_BACK": "下背伸展",
    "UPPER_BACK": "上背伸展",
    "THORACIC": "胸椎伸展",
    "SPINE": "脊椎伸展",
    "GLUTE": "臀部伸展",
    "ADDUCTOR": "內收肌伸展",
    "WRIST": "手腕伸展",
    "FOREARM": "前臂伸展",
    "ANKLE": "腳踝伸展",
}


def label_exercise_key(key: str) -> str:
    """Return a zh-TW label, or a title-case fallback for an unknown key.

    Already-human labels (including labels this function produced) are
    returned unchanged. Empty and placeholder keys such as ``UNKNOWN``
    become an empty string so callers can skip them.
    """
    token = " ".join(key.split())
    if not token:
        return ""
    upper = token.upper()
    if upper in _IGNORED_KEYS:
        return ""
    mapped = _LABELS.get(upper)
    if mapped is not None:
        return mapped
    if upper.startswith("STRETCH_"):
        part = upper[len("STRETCH_") :]
        if part in _STRETCH_PARTS:
            return _STRETCH_PARTS[part]
        if part in _LABELS:
            return _LABELS[part]
        titled = part.replace("_", " ").title()
        return f"{titled} 伸展" if titled else ""
    if upper.startswith("WEIGHTED_") and len(upper) > len("WEIGHTED_"):
        inner = label_exercise_key(upper[len("WEIGHTED_") :])
        return f"負重{inner}" if inner else ""
    if "_" in token or token.isupper():
        return token.replace("_", " ").title()
    return token


def display_exercise_identity(exercise_names: Any, category: Any) -> str | None:
    """Resolve one set to a single display identity.

    Concrete names win. A category is used only when every name is empty,
    so two different movements are not collapsed just because both names
    were null.
    """
    labels: list[str] = []
    values = (
        exercise_names
        if isinstance(exercise_names, Sequence) and not isinstance(exercise_names, (str, bytes, bytearray))
        else ()
    )
    for name in values:
        if not isinstance(name, str):
            continue
        labeled = label_exercise_key(name)
        if labeled and labeled not in labels:
            labels.append(labeled)
    if labels:
        return " / ".join(labels)
    if isinstance(category, str):
        labeled = label_exercise_key(category)
        if labeled:
            return labeled
    return None
