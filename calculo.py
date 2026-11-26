import calendar
from datetime import date

import config

DIAS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def fmt(minutos):
    sinal = "-" if minutos < 0 else ""
    minutos = abs(int(minutos))
    return f"{sinal}{minutos // 60}:{minutos % 60:02d}"


def eh_feriado(d, feriados=frozenset()):
    return d.isoformat() in feriados


def eh_folga(d, feriados=frozenset()):
    return d.weekday() == 6 or eh_feriado(d, feriados)


def previsto(d, feriados=frozenset()):
    return 0 if eh_folga(d, feriados) else config.JORNADA_MIN[d.weekday()]


def minutos_trabalhados(ms):
    total = 0
    if len(ms) >= 2:
        total += (ms[1] - ms[0]).total_seconds() // 60
    if len(ms) >= 4:
        total += (ms[3] - ms[2]).total_seconds() // 60
    return int(total)


def intervalo_min(ms):
    return int((ms[2] - ms[1]).total_seconds() // 60) if len(ms) >= 3 else None


def _vazio(d):
    return {"data": d, "marcacoes": [], "trabalhado": 0, "previsto": 0, "extra50": 0, "extra100": 0,
            "falta": 0, "abonado": 0, "falta_dia": False, "incompleto": False, "obs": ""}


def resumo_dia(d, ms, feriados=frozenset(), abono=None):
    """ms: batidas do dia (datetimes ordenados). abono: {'tipo':..., 'motivo':...} se houver justificativa aprovada."""
    folga, prev = eh_folga(d, feriados), previsto(d, feriados)
    trab = minutos_trabalhados(ms)
    r = _vazio(d)
    r.update(marcacoes=ms, trabalhado=trab, previsto=prev)
    notas = []
    incompleto = len(ms) % 2 == 1 or (not folga and d.weekday() < 5 and 0 < len(ms) < 4)
    r["incompleto"] = incompleto

    if folga:
        notas.append("Feriado" if eh_feriado(d, feriados) else "Domingo")
        r["extra100"] = trab
        if incompleto:
            notas.append("Batida incompleta")
    elif not ms:
        if prev:
            r["falta"], r["falta_dia"] = prev, True
            notas.append("Falta")
    elif incompleto:
        notas.append("Batida incompleta")
    else:
        saldo = trab - prev
        if abs(saldo) > config.TOLERANCIA_MIN:
            if saldo > 0:
                r["extra50"] = saldo
            else:
                r["falta"] = -saldo
                notas.append("Atraso/saída antecipada")

    iv = intervalo_min(ms)
    if iv is not None and not folga and iv < config.ALMOCO_MIN:
        notas.append(f"Intervalo de {iv} min (menor que {config.ALMOCO_MIN})")

    if abono and r["falta"] > 0:
        r["abonado"], r["falta"], r["falta_dia"] = r["falta"], 0, False
        notas = [n for n in notas if n not in ("Falta", "Atraso/saída antecipada")]
        notas.append(f"Abonado: {abono['tipo']}")
    r["obs"] = "; ".join(notas)
    return r


def relatorio_mensal(valor_em, marcs_por_dia, ano, mes, hoje=None, feriados=frozenset(), abonos=None):
    """valor_em: função data -> valor da hora vigente naquele dia (permite reajustes no meio do mês)."""
    hoje, abonos = hoje or date.today(), abonos or {}
    dias = []
    for n in range(1, calendar.monthrange(ano, mes)[1] + 1):
        d = date(ano, mes, n)
        dias.append(_vazio(d) if d > hoje else resumo_dia(d, marcs_por_dia.get(d, []), feriados, abonos.get(d)))

    t = {k: sum(x[k] for x in dias) for k in ("trabalhado", "extra50", "extra100", "falta", "abonado")}
    t["incompletos"] = sum(1 for x in dias if x["incompleto"])
    t["faltas_dias"] = sum(1 for x in dias if x["falta_dia"])
    extras = desconto = 0.0
    for x in dias:
        v = valor_em(x["data"])
        extras += x["extra50"] / 60 * v * (1 + config.ADICIONAL_EXTRA) + x["extra100"] / 60 * v * (1 + config.ADICIONAL_DOMINGO_FERIADO)
        desconto += x["falta"] / 60 * v
    t["valor_extras"], t["desconto"] = round(extras, 2), round(desconto, 2)
    t["saldo"] = round(extras - desconto, 2)
    return dias, t
