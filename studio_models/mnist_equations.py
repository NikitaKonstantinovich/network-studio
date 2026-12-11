"""Port contracts shared by the equation form, compiler and MNIST experiment."""
from __future__ import annotations

if __package__:
    from .language import ModelType
else:
    from language import ModelType


KINDS = {"neuron": "Нейрон", "astrocyte": "Астроцит", "synapse": "Синапс"}
INPUTS = {
    "neuron": {"exc": ("mV", "сумма входных синаптических сигналов"),
               "inh": ("mV", "боковое торможение"), "glia": ("1", "выход астроцита"),
               "training": ("1", "1 при обучении, 0 при оценке")},
    "astrocyte": {"firing": ("1", "предыдущий спайк своего нейрона"),
                  "drive": ("mV", "суммарный сигнал входных синапсов"),
                  "training": ("1", "1 при обучении, 0 при оценке")},
    "synapse": {"pre": ("1", "спайк пикселя"), "post": ("1", "спайк выходного нейрона"),
                "w": ("1", "вес контакта до обновления"), "xpre": ("1", "след предыдущих входных спайков"),
                "xpost": ("1", "след предыдущих выходных спайков"), "glia": ("1", "выход астроцита"),
                "etaPre": ("1", "коэффициент депрессии ветви"), "etaPost": ("1", "коэффициент потенциации ветви"),
                "factor": ("1", "множитель LTP выбранной ветви"), "repair": ("1", "1 в ветви A-STDP"),
                "training": ("1", "1 при обучении, 0 при оценке")}
}
OUTPUTS = {"neuron": {},
           "astrocyte": {"gain": ("1", "Обратная связь к нейрону и синапсам")},
           "synapse": {"current": ("mV", "Сигнал к выходному нейрону"), "delta": ("1", "Изменение веса за один такт обучения")}}
FORMAT = "studio-mnist-equations-1"


def blank_type(kind):
    return {"kind": kind, "version": 1, "id": "", "states": [], "parameters": [], "events": [],
            "inputs": [{"name": k, "unit": unit} for k, (unit, _) in INPUTS[kind].items()],
            "outputs": [{"name": k, "unit": unit, "expr": ""} for k, (unit, _) in OUTPUTS[kind].items()]}


def check_type(raw, kind):
    if not isinstance(raw, dict) or raw.get("kind") != kind:
        raise ValueError(f"Требуется тип «{KINDS[kind]}».")
    if not raw.get("id"):
        raise ValueError("Введите имя модели латиницей.")
    for key, expected in (("inputs", INPUTS[kind]), ("outputs", OUTPUTS[kind])):
        actual = {p["name"]: p.get("unit", "1") for p in raw.get(key, [])}
        if actual != {k: unit for k, (unit, _) in expected.items()}:
            ports = ", ".join(f"{n} [{u}]" for n, (u, _) in expected.items()) or "spike (событие)"
            raise ValueError(f"Интерфейс {key} модели «{KINDS[kind]}» должен соответствовать MNIST: {ports}.")
    if kind == "neuron" and not raw.get("events"):
        raise ValueError("Задайте условие спайка нейрона в разделе событий.")
    try:
        return ModelType(raw, require_states=False)
    except (ValueError, KeyError, TypeError) as exc:
        msg = str(exc).replace("incompatible dimensions","несовместимые единицы").replace(
            "unknown variable","неизвестная переменная").replace("invalid or reserved identifier",
            "недопустимое или зарезервированное имя").replace("expected a comparison","нужно сравнение").replace(
            "expected a nonempty expression of <= 2048 characters","введите формулу до 2048 символов")
        raise ValueError(f"{KINDS[kind]} «{raw['id']}» · {msg}") from exc


class CoupledModels:
    def __init__(self, spec):
        if not isinstance(spec, dict) or spec.get("format") != FORMAT:
            raise ValueError("Неизвестный формат уравнений MNIST.")
        self.types = {kind: check_type(spec.get(kind), kind) for kind in KINDS}
        self.carry = spec.get("carry") or None
        if self.carry is not None and self.carry not in self.types["neuron"].states:
            raise ValueError("Выберите существующую координату нейрона для переноса между обучающими изображениями.")
        self.initial_carry = self.types["neuron"].initial[self.carry] if self.carry else 0.


def replay_differences(config, previous):
    fields = {"preset":"Набор данных", "outputs":"Выходные нейроны", "seed":"Seed генератора",
              "repeats":"Повторы повреждения", "bins":"Длительность изображения", "peak_hz":"Пиковая частота",
              "recovery_epochs":"Эпохи восстановления", "baseline_selection":"Базовая сеть"}
    return [label for key,label in fields.items()
            if config.get(key, "last_epoch" if key=="baseline_selection" else None)
            != previous.get(key, "last_epoch" if key=="baseline_selection" else None)]


def check_config(config):
    if "equation_models" not in config:
        return None
    if config.get("calcium_control"):
        raise ValueError("В опыте с авторскими уравнениями астроцит уже подключён в обеих ветвях.")
    return CoupledModels(config["equation_models"])
