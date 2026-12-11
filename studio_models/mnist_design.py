"""Compile an explicitly assembled MNIST graph to the paired experiment's supported operators."""
import math


def require_fields(obj, names, context):
    if not isinstance(obj, dict):
        raise ValueError(f"{context} — ожидается объект.")
    missing = set(names) - obj.keys()
    extra = obj.keys() - set(names)
    if missing:
        raise ValueError(f"{context} — заполните поля {', '.join(sorted(missing))}.")
    if extra:
        raise ValueError(f"{context} — неизвестные поля {', '.join(sorted(extra))}.")


def elements(design, group, fields, label):
    rows = design[group]
    if not isinstance(rows, list):
        raise ValueError(f"{label} должны быть списком.")
    seen = set()
    for row in rows:
        require_fields(row, fields, label)
        name = row["id"]
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError(f"{label} — введите имя без пробелов по краям.")
        if name in seen:
            raise ValueError(f"{label} — имя «{name}» использовано дважды.")
        seen.add(name)
    return rows


def populations(design):
    require_fields(design, ("populations", "projections", "rules"), "Схема MNIST")
    rows = elements(design, "populations", ("id", "kind", "size"), "Популяции")
    by_kind = {row["kind"]: row for row in rows if isinstance(row["kind"], str)}
    if len(rows) != 2 or set(by_kind) != {"poisson_pixels", "adaptive_lif"}:
        raise ValueError("Добавьте одну популяцию пуассоновских входов и одну популяцию адаптивных LIF.")
    inputs, cells = by_kind["poisson_pixels"], by_kind["adaptive_lif"]
    if type(inputs["size"]) is not int or inputs["size"] != 784:
        raise ValueError(f"Вход «{inputs['id']}» должен содержать 784 источника, по одному на каждый пиксель.")
    if type(cells["size"]) is not int or cells["size"] not in (225, 400):
        raise ValueError(f"Для «{cells['id']}» укажите 225 или 400 выходных нейронов.")
    return inputs, cells


def compile_design(config):
    if "network_design" not in config:
        return None
    design = config["network_design"]
    inputs, cells = populations(design)
    if type(config.get("outputs")) is not int or config["outputs"] != cells["size"]:
        raise ValueError("Число выходов опыта должно совпадать с размером популяции адаптивных LIF.")
    expected = {"plastic_excitation": (inputs["id"], cells["id"], "all_to_all"),
                "lateral_inhibition": (cells["id"], cells["id"], "all_except_self")}
    projections = elements(design, "projections", ("id", "kind", "source", "target", "pattern"), "Проекции")
    by_kind = {p["kind"]: p for p in projections if isinstance(p["kind"], str)}
    if len(projections) != 2 or set(by_kind) != set(expected):
        raise ValueError("Добавьте две проекции — входное пластичное возбуждение и боковое торможение.")
    for kind, (source, target, pattern) in expected.items():
        p = by_kind[kind]
        if (p["source"], p["target"], p["pattern"]) != (source, target, pattern):
            scheme = "все со всеми" if pattern == "all_to_all" else "все со всеми без самосвязей"
            raise ValueError(f"Для проекции «{p['id']}» нужны направление {source} → {target} и схема «{scheme}».")
    rules = elements(design, "rules", ("id", "role", "projection", "eta_pre", "eta_post", "power"), "Правила обучения")
    roles = {rule["role"] for rule in rules if isinstance(rule["role"], str)}
    if len(rules) != 2 or roles != {"stdp", "astdp"}:
        raise ValueError("Добавьте по одному правилу для ветвей STDP и A-STDP.")
    recipes = {}
    plastic = by_kind["plastic_excitation"]["id"]
    for rule in rules:
        if rule["projection"] != plastic:
            raise ValueError(f"Привяжите правило «{rule['id']}» к пластичной проекции «{plastic}».")
        recipe = {}
        for field in ("eta_pre", "eta_post", "power"):
            value = rule[field]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Для {field} в правиле «{rule['id']}» нужно конечное неотрицательное число.")
            recipe[field] = float(value)
        recipes[rule["role"]] = recipe
    return recipes
