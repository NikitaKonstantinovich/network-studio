"""Inspectable model definitions for the MNIST equation editor and their original experiments."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import math

from app import HERE, load
from mnist_equations import blank_type

MNIST = "Базовые · MNIST"
NATIVE = "Базовые · Network Studio"
EXAMPLES = "Примеры программы"
PERSONAL = "Моя библиотека"
PROJECT = "Текущий проект"


@dataclass
class Entry:
    key: str
    title: str
    group: str
    model: dict
    carry: str = ""
    note: str = ""
    source: str = ""
    reference: object = ""
    preset: int | None = None
    based_on: str = ""
    revision: int = 0


def state(name, unit, initial, rhs):
    return dict(name=name, unit=unit, initial=initial, rhs=rhs)


def param(name, unit, value):
    return dict(name=name, unit=unit, value=value)


def event(when, assignments=(), direction="level"):
    return dict(when=when, direction=direction, set=[dict(name=k,expr=v) for k,v in assignments])


def model(kind, name, states=(), params=(), events=(), **outputs):
    raw = blank_type(kind)
    raw.update(id=name,states=list(states),parameters=[dict(p,unit=p.get("unit","1")) for p in params],events=list(events))
    for port in raw["outputs"]:
        port["expr"] = outputs[port["name"]]
    return raw


PAIR = "etaPost*post*xpre*factor - etaPre*pre*xpost"


def digits():
    adaptive = model("neuron","AdaptiveLIF",[
        state("v","mV",-65,"((ref <= 0*ms)*((rest-v)*(1-exp(-dt_ms/tauM))+exc+inh) + (ref > 0*ms)*(resetV-v))/dt_ms"),
        state("theta","mV",0,"training*theta*(exp(-dt_ms/tauTheta)-1)/dt_ms"),
        state("ref","ms",0,"-min(ref,dt_ms)/dt_ms"),
        state("ready","1",1,"((ref <= 0*ms)-ready)/dt_ms")],
        [param("rest","mV",-65),param("resetV","mV",-60),param("threshold","mV",-52),
         param("jump","mV",.05),param("tauM","ms",100),param("tauTheta","ms",1e7),param("hold","ms",5)],
        [event("ready*(v >= threshold+theta) > 0",[("v","resetV"),("theta","theta+training*jump"),("ref","hold")])])
    yield Entry("mnist-lif","Адаптивный LIF",MNIST,adaptive,"theta",
                "Экспоненциальная утечка, рефрактерный период 5 мс и адаптивный порог theta. Выбор модели передаёт настройку переноса theta между обучающими изображениями.",
                "digits/network.py · Reference.present",
                "v = rest + (v − rest) exp(−dt/100 мс) + вход; во время рефрактерности v = −60 мВ.\n"
                "Спайк при v ≥ −52 мВ + theta. На обучении theta затухает с τ = 10⁷ мс и увеличивается на 0,05 мВ при спайке.")
    yield Entry("mnist-pair","STDP / A-STDP по ветви опыта",MNIST,
                model("synapse","PairedSTDP",current="pre*w*mV",delta=PAIR),
                note="Основное правило полного MNIST. В STDP множитель factor равен 1, в A-STDP — (w/Q98)² при стандартных настройках.",
                source="digits/network.py · updates и Reference.present",
                reference="Δw = ηpost·post·xpre·F − ηpre·pre·xpost. В STDP F=1. В A-STDP F=(w/Q₉₈)², а при нулевом Q₉₈ потенциация равна нулю. Q₉₈ вычисляется по весам в начале изображения. Следы затухают с τ=20 мс и устанавливаются в 1 после события. Обновляются только уцелевшие контакты во время обучения.")
    yield Entry("mnist-stdp","Парная STDP без весового множителя",MNIST,
                model("synapse","PairSTDP",current="pre*w*mV",delta="etaPost*post*xpre - etaPre*pre*xpost"),
                note="Формула обычной STDP действует в обеих ветвях. Для штатного сравнения двух правил выберите «STDP / A-STDP по ветви опыта».",
                source="digits/network.py · updates, ветвь stdp",
                reference="Δw = ηpost·post·xpre − ηpre·pre·xpost. Следы берутся после затухания и перед записью текущего спайка. Вес ограничивается диапазоном [0,1].")
    yield Entry("mnist-neutral","Нейтральная обратная связь",MNIST,model("astrocyte","NoFeedback",gain="0"),
                note="Нулевой gain воспроизводит базовый MNIST без влияния астроцита.",source="digits/protocol.py · базовый опыт",
                reference="В штатном сравнении STDP и A-STDP контроллер кальция отключён. В тройке уравнений этому соответствует постоянный выход gain = 0.")
    yield Entry("mnist-calcium-stdp","Кальций-зависимая STDP · контроль MNIST",MNIST,
                model("synapse","CalciumSTDP",current="pre*w*mV",delta="etaPost*post*xpre*(1+repair*glia) - etaPre*pre*xpost"),
                note="Сигнал gain астроцита приходит на вход glia. Обычная ветвь использует единичный множитель, ветвь A-STDP — 1+glia. Это сравнение с кальциевой модуляцией. В исходном протоколе calcium является отдельной третьей ветвью.",
                source="digits/network.py · updates, ветвь calcium",
                reference="В контрольной ветви calcium потенциация равна etaPost·post·xpre·(1+gain). Депрессия равна etaPre·pre·xpost. В оригинале контроллер обрабатывает текущий спайк; в тройке уравнений вход firing получает его со следующего такта.")
    raw = load(HERE/"digits/calcium.json")["astro_model"]
    calcium = model("astrocyte",raw["id"],params=copy.deepcopy(raw["parameters"]),gain="calcium")
    # 'drive' is the incoming synaptic signal in the three-model protocol.
    calcium["states"] = [dict(s,name="activity" if s["name"]=="drive" else s["name"],
                               rhs=s["rhs"].replace("drive","activity")) for s in raw["states"]]
    yield Entry("mnist-recovery","Кальциевая обратная связь · RecoveryAstro",MNIST,calcium,
                note="Координата drive исходника названа activity, чтобы освободить имя входа MNIST. В этой схеме firing приходит от нейрона с предыдущего такта.",
                source="digits/calcium.json · astro_model",reference=raw)


def native_neurons():
    ext = "max(-limitI,min(limitI,inputScale*(exc+inh)))"
    izh = model("neuron","IzhikevichRS",[
        state("v","mV",-65,f"(0.04*v**2/mV + 5*v + 140*mV-u + bias+{ext})/ms"),
        state("u","mV",-13,"a*(b*v-u)/ms")],
        [param("a","1",.02),param("b","1",.2),param("c","mV",-65),param("d","mV",8),
         param("peak","mV",30),param("bias","mV",0),param("inputScale","1",1),param("limitI","mV",30)],
        [event("v >= peak",[("v","c"),("u","u+d")])])
    yield Entry("native-izh","Ижикевич · регулярные спайки (RS)",NATIVE,izh,
                note="Уравнения и сброс RS. В MNIST вход exc + inh масштабируется и ограничивается параметрами inputScale и limitI; события привязаны к сетке 1 мс.",
                source="network.cpp · derivative; network.h · Neuron; integrator.cpp · сброс",preset=4,
                reference="dv/dt = 0,04v² + 5v + 140 − u + I\ndu/dt = a(bv−u), t в мс.\n"
                          "При v ≥ 30 мВ: v ← c, u ← u+d.\na = 0,02; b = 0,2; c = −65; d = 8. Начально v = −65, u = bv.")
    # Exponential gate and voltage increments are stable on the MNIST frame grid.
    # Over one frame the voltage and gates used as coefficients are frozen.
    def trap(z):
        return f"(max(abs({z}),1e-7)/max(abs(exp({z})-1),1e-7))"
    am,bm = trap("-(v/mV+40)/10"), "(4*exp(-(v/mV+65)/18))"
    ah,bh = "(0.07*exp(-(v/mV+65)/20))","(1/(1+exp(-(v/mV+35)/10)))"
    an,bn = "(0.1*"+trap("-(v/mV+55)/10")+")","(0.125*exp(-(v/mV+65)/80))"
    def gate(name,initial,alpha,beta):
        rate = f"({alpha}+{beta})"
        return state(name,"1",initial,f"({alpha}/{rate}-{name})*(1-exp(-{rate}*dt_ms/ms))/dt_ms")
    gsum = "(gNa*m**3*h+gK*n**4+gL)"
    current = f"(gNa*m**3*h*(ENa-v)+gK*n**4*(EK-v)+gL*(EL-v)+bias+{ext})"
    def steady(a,b):
        return a/(a+b)
    v0 = -65.
    m0 = steady((-(v0+40)/10)/math.expm1(-(v0+40)/10),4.)
    h0 = steady(.07,1/(1+math.exp(-(v0+35)/10)))
    n0 = steady(.1*(-(v0+55)/10)/math.expm1(-(v0+55)/10),.125)
    hh = model("neuron","HodgkinHuxley",[
        state("v","mV",v0,f"{current}*(1-exp(-{gsum}*dt_ms/(Cm*ms)))/({gsum}*dt_ms)"),
        gate("m",m0,am,bm),gate("h",h0,ah,bh),gate("n",n0,an,bn)],
        [param("Cm","1",1),param("gNa","1",120),param("gK","1",36),param("gL","1",.3),
         param("ENa","mV",50),param("EK","mV",-77),param("EL","mV",-54.387),param("peak","mV",0),
         param("bias","mV",0),param("inputScale","1",1),param("limitI","mV",30)],
        [event("v >= peak",direction="rising")])
    yield Entry("native-hh","Ходжкин–Хаксли (HH)",NATIVE,hh,
                note="Для сетки MNIST применены экспоненциальные приращения при фиксированных коэффициентах шага. Ёмкость и проводимости заданы числами в исходных единицах. limitI ограничивает вход. Родной опыт использует адаптивный RK4 и исходные размерности.",
                source="vendor/systems/neuro_astro/model.cuh · hh_rhs; network.cpp · initial_state",preset=0,
                reference="Cm dV/dt = gNa m³h (ENa−V) + gK n⁴ (EK−V) + gL (EL−V) + I.\n"
                          "dx/dt = αx(V)(1−x) − βx(V)x, x = m, h, n.\n"
                          "αm = 0,1 vtrap(−V−40,10); βm = 4 exp(−(V+65)/18).\n"
                          "αh = 0,07 exp(−(V+65)/20); βh = 1/(1+exp(−(V+35)/10)).\n"
                          "αn = 0,01 vtrap(−V−55,10); βn = 0,125 exp(−(V+65)/80).\n"
                          "vtrap(x,k) = x/expm1(x/k), предел при x=0 равен k. Время в мс, напряжение в мВ. "
                          "Спайк регистрируется при пересечении 0 мВ вверх без сброса.")


def native_astro():
    params = [param(k,"1",v) for k,v in dict(on=.30,off=.50,ob=.5,od=.02,o3=2.,o5=.04,
              oc=6.,ol=.11,op=.9,rho=.185,o2=.2,ua=.6,og=1.,ogr=1.5,os=.05).items()]
    params += [param(k,"uM",v) for k,v in dict(kappa=1.5,kDelta=.10,kd=.70,k3=1.,kp=.10,ct=2.,
               d1=.13,d2=1.049,d3=.9434,d5=.08234,threshold=.2,releaseG=5.,driveScale=.01).items()]
    params += [param("tauA","s",1.5)]
    ip = "(ob*receptor + od*kappa/(kappa+ip3)*ca**2/(ca**2+kDelta**2) - o3*ca**4/(ca**4+kd**4)*ip3/(ip3+k3) - o5*ip3/uM)*uM/s"
    ca = "((oc*(ip3/(ip3+d1)*ca/(ca+d5))**3*h**3+ol)*(ct-(1+rho)*ca) - op*uM*ca**2/(ca**2+kp**2))/s"
    raw = model("astrocyte","AstroIP3Ca",[
        state("receptor","1",0,"(on*driveScale/uM*max(0,drive/mV)*(1-receptor)-off*receptor)/s"),
        state("ip3","uM",.16,ip),state("ca","uM",.1,ca),
        state("h","1",.9,"o2*(d2*(ip3+d1)/(ip3+d3)*(1-h)-ca*h)/(uM*s)"),
        state("resource","1",1,"(1-resource)/tauA"),state("gliotransmitter","uM",0,"-og*gliotransmitter/s"),
        state("binding","1",0,"(ogr*gliotransmitter/uM*(1-binding)-os*binding)/s")],params,
        [event("ca >= threshold",[("gliotransmitter","gliotransmitter+releaseG*ua*resource"),
                                   ("resource","resource*(1-ua)")],"rising")],gain="binding")
    return Entry("native-ip3","Астроцит IP₃/Ca²⁺ · семь координат",NATIVE,raw,
        note="В нативной сети рецептор получает сумму spill·Y от контактов. В этой адаптации концентрацию на входе задаёт driveScale·max(0, drive/mV). gain передаёт занятость пресинаптического рецептора binding. Диффузионные связи и отдельный ток SIC доступны в исходном опыте.",
        source="network.cpp · derivative; integrator.cpp · выброс глиотрансмиттера",preset=0,
        reference="Время в секундах, концентрации в мкМ. Hₙ(x,K) = xⁿ/(xⁿ+Kⁿ).\n"
                  "ΓA′ = ON·Σ(spill·Y)·(1−ΓA) − ΩN·ΓA.\n"
                  "IP₃′ = Oβ·ΓA + Oδ·κδ/(κδ+IP₃)·H₂(Ca,Kδ) − O3K·H₄(Ca,KD)·IP₃/(IP₃+K3K) − Ω5P·IP₃.\n"
                  "m = IP₃/(IP₃+d1)·Ca/(Ca+d5), q = d2·(IP₃+d1)/(IP₃+d3).\n"
                  "Ca′ = (ΩC·m³·h³+ΩL)·(CT−(1+ρA)·Ca) − OP·H₂(Ca,KP).\n"
                  "h′ = O2·(q·(1−h)−Ca·h).\nxA′ = (1−xA)/τA.\nGA′ = −ΩG·GA.\nΓS′ = OG·GA·(1−ΓS)−ΩS·ΓS.\n"
                  "При пересечении кальциевого порога вверх r = UA·xA, xA ← xA−r, GA ← GA+Grelease·r. "
                  "Ток SIC равен gSIC·GA/(KSIC+GA)·(Esyn−Vpost). При включённой обратной связи U = Ubase+(α−Ubase)·ΓS. "
                  "Щелевые контакты передают разности концентраций IP₃ и Ca.")


def native_synapses():
    for key,title,name in (("exp","Экспоненциальный ток","ExponentialCurrent"),
                           ("stp","Проводимостный синапс с STP","ConductanceSTP"),
                           ("tm","Цодыкс–Маркрам (TM)","TsodyksMarkram")):
        params = [param("tauS","ms",10 if key=="tm" else 5),param("yRelease","uM",1000),param("omegaY","Hz",40)]
        states = [state("activity","1",0,"-activity/tauS"),state("glu","uM",0,"-omegaY*glu")]
        actions = [("activity","activity+1"),("glu","glu+yRelease")]
        if key!="exp":
            params += [param("util","1",.5 if key=="tm" else .25),param("alpha","1",.8),
                       param("tauF","ms",1000 if key=="tm" else 200),param("tauD","ms",50 if key=="tm" else 300)]
            states += [state("u","1",0,"-u/tauF"),state("x","1",1,"(1-x-activity)/tauD" if key=="tm" else "(1-x)/tauD")]
            actions = [("u","u+(util+(alpha-util)*glia)*(1-u)"),("activity","activity+u*x"),
                       ("glu","glu+yRelease*u*x"),("x","x-u*x")]
        if key=="stp":
            params += [param("conductance","1",.25),param("reversal","mV",0),param("vHold","mV",-65)]
            current = "conductance*w*activity*(reversal-vHold)"
            note = "Для MNIST движущая сила вычисляется при заданном vHold (фиксация напряжения). Исходный решатель использует фактическое Vpost. Выход glu хранится в контакте; вход астроцита в MNIST задаётся моделью астроцита."
        else:
            params += [param("strength","mV",.05 if key=="exp" else 40)]
            current = "w*strength*activity"
            note = "Входная проекция MNIST передаёт сигнал в мВ. Локальный glu отслеживает выброс; астроцит MNIST получает суммарный drive."
        raw = model("synapse",name,states,params,[event("pre > 0",actions)],current=current,delta=PAIR)
        yield Entry("native-"+key,title,NATIVE,raw,note=note+" delta задаёт пластичность ветви MNIST.",
                    source="network.cpp · derivative; integrator.cpp · доставки спайков",preset=5 if key=="tm" else 6 if key=="exp" else 0,
                    reference=("I = g·w·s·(Erev−Vpost)." if key=="stp" else "I = w·gain·activity.")+
                    (" При доставке activity ← activity+1." if key=="exp" else
                     " При доставке u ← u+U(1−u), r = u·x, x ← x−r, activity ← activity+r. Между событиями du/dt = −u/τF. " +
                     ("dx/dt = (1−x−activity)/τD." if key=="tm" else "dx/dt = (1−x)/τD."))+
                    "\nd(activity)/dt = −activity/τsyn. dY/dt = −ΩY·Y. У возбуждающего контакта Y растёт на Yrelease·r. "
                    "Для экспоненциального контакта r=1. Начальные параметры транспорта взяты из открываемого опыта. "
                    "Задержка и правило обучения исходного опыта настраиваются в основном окне.")


def author_examples():
    types = {t["id"]: t for t in load(HERE/"examples/closed_loop.json")["types"]}
    original = types["LIF"]
    raw = model("neuron","LIF", [state("v","mV",0,"(bias+glia*sicScale-v)/tau + (exc+inh)/ms")],
        [param("tau","ms",20),param("bias","mV",25),param("threshold","mV",15),param("sicScale","mV",10)],
        copy.deepcopy(original["events"]))
    yield Entry("example-lif","LIF · замкнутая сеть",EXAMPLES,raw,note="drive исходной модели перенесён в bias; sic получает glia·sicScale. Добавлены входы MNIST exc и inh.",
                source="examples/closed_loop.json · LIF",reference=original)
    original = types["Calcium"]
    raw = model("astrocyte","Calcium",[state("trace","1",0,"(max(0,drive/mV)-trace)/tauG"),
                                      state("ca","1",0,"(trace-ca)/tauCa")],copy.deepcopy(original["parameters"]),gain="ca")
    yield Entry("example-ca","Кальциевый фильтр · замкнутая сеть",EXAMPLES,raw,note="Вход glu сопоставлен с положительной частью drive/mV; выход gain берётся из ca.",
                source="examples/closed_loop.json · Calcium",reference=original)
    original = types["ExpSTDP"]
    raw = model("synapse","ExpSTDP",[state("g","1",0,"-g/tau"),state("preTrace","1",0,"-preTrace/tauTrace"),
            state("postTrace","1",0,"-postTrace/tauTrace"),state("dw","1",0,"-dw/dt_ms")],
        copy.deepcopy(original["parameters"]),[event("pre+post > 0",[("g","g+pre*w"),("dw","eta*(post*preTrace-pre*postTrace)"),
                ("preTrace","preTrace+pre"),("postTrace","postTrace+post")])],current="g*mV",delta="dw")
    yield Entry("example-exp","ExpSTDP · замкнутая сеть",EXAMPLES,raw,note="Вес хранит протокол MNIST; delta выдаёт приращение из исходного правила. Собственные следы накапливают спайки. Закон одинаков в обеих ветвях.",
                source="examples/closed_loop.json · ExpSTDP",reference=original)


def builtins():
    rows = [*digits(),*native_neurons(),native_astro(),*native_synapses(),*author_examples()]
    return {entry.key:entry for entry in rows}
