import os
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import config
from calculo import DIAS, fmt

AZUL = colors.HexColor("#010066")


def brl(v):
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def gerar_pdf(func, ano, mes, dias, t, valor_hora=None, fechado_em=None):
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=1.5 * cm, rightMargin=1.5 * cm,
                            topMargin=1.2 * cm, bottomMargin=1.2 * cm)
    st = getSampleStyleSheet()
    obs_st = ParagraphStyle("obs", parent=st["Normal"], fontSize=7, leading=8)
    cpf = func["cpf"]
    cpf_f = f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}" if cpf and len(cpf) == 11 else (cpf or "")
    valor_hora = func["valor_hora"] if valor_hora is None else valor_hora
    logo = os.path.join(os.path.dirname(__file__), "static", "logo.png")
    cab = Table([[Image(logo, width=1.8 * cm, height=1.8 * cm),
                  [Paragraph(f"<b>{config.LOJA_NOME}</b> - Espelho de Ponto", st["Heading2"]),
                   Paragraph(f"<b>Funcionário:</b> {func['nome']} &nbsp;&nbsp; <b>CPF:</b> {cpf_f} &nbsp;&nbsp; "
                             f"<b>Período:</b> {mes:02d}/{ano} &nbsp;&nbsp; "
                             f"<b>Valor da hora:</b> {brl(valor_hora)}", st["Normal"])]]],
                colWidths=[2.2 * cm, 23 * cm])
    cab.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 2, AZUL)]))
    el = [cab, Spacer(1, 0.3 * cm)]

    rows = [["Data", "Dia", "Entrada", "Saída alm.", "Volta alm.", "Saída", "Trabalhado", "Extra 50%",
             "Extra 100%", "Falta/Atraso", "Abonado", "Observação"]]
    for d in dias:
        h = [m.strftime("%H:%M") for m in d["marcacoes"]] + [""] * 4
        rows.append([d["data"].strftime("%d/%m"), DIAS[d["data"].weekday()], *h[:4],
                     fmt(d["trabalhado"]) if d["trabalhado"] else "",
                     fmt(d["extra50"]) if d["extra50"] else "",
                     fmt(d["extra100"]) if d["extra100"] else "",
                     fmt(d["falta"]) if d["falta"] else "",
                     fmt(d["abonado"]) if d["abonado"] else "",
                     Paragraph(d["obs"], obs_st)])
    rows.append(["TOTAL", "", "", "", "", "", fmt(t["trabalhado"]), fmt(t["extra50"]), fmt(t["extra100"]),
                 fmt(t["falta"]), fmt(t["abonado"]), ""])

    tab = Table(rows, repeatRows=1, colWidths=[1.4 * cm, 1.1 * cm, 1.7 * cm, 1.9 * cm, 1.9 * cm, 1.7 * cm, 2.1 * cm,
                                              2.0 * cm, 2.1 * cm, 2.3 * cm, 1.9 * cm, 5.6 * cm])
    estilo = [("FONTSIZE", (0, 0), (-1, -1), 7.5), ("BACKGROUND", (0, 0), (-1, 0), AZUL),
              ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
              ("ALIGN", (0, 0), (-2, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
              ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e6e6e6"))]
    for i, d in enumerate(dias, start=1):
        if d["obs"].startswith(("Domingo", "Feriado")):
            estilo.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#f3f3f3")))
        if d["falta_dia"] or d["incompleto"]:
            estilo.append(("BACKGROUND", (-1, i), (-1, i), colors.HexColor("#ffe3e3")))
        if d["abonado"]:
            estilo.append(("BACKGROUND", (-2, i), (-1, i), colors.HexColor("#e3f0ff")))
    tab.setStyle(TableStyle(estilo))
    el += [tab, Spacer(1, 0.4 * cm)]

    resumo = [["Valor das horas extras", brl(t["valor_extras"])],
              ["Desconto de faltas/atrasos", "- " + brl(t["desconto"])],
              ["Horas abonadas (justificadas, sem desconto)", fmt(t["abonado"])],
              ["Saldo a pagar (extras - descontos)", brl(t["saldo"])]]
    rt = Table(resumo, colWidths=[8.5 * cm, 4 * cm], hAlign="LEFT")
    rt.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("ALIGN", (1, 0), (1, -1), "RIGHT")]))
    el.append(rt)
    if t["incompletos"]:
        el.append(Paragraph(f"<font color='red'>Atenção: {t['incompletos']} dia(s) com batida incompleta "
                            f"não tiveram horas calculadas.</font>", st["Normal"]))
    if fechado_em:
        el.append(Paragraph(f"Mês fechado em {fechado_em[8:10]}/{fechado_em[5:7]}/{fechado_em[:4]}.", st["Normal"]))
    el += [Spacer(1, 1.0 * cm),
           Paragraph("______________________________ &nbsp;&nbsp;&nbsp;&nbsp;&nbsp; ______________________________<br/>"
                     "Funcionário" + "&nbsp;" * 70 + "Empregador", st["Normal"])]
    doc.build(el)
    buf.seek(0)
    return buf
