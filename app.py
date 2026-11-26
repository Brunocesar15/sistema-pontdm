import base64
import calendar
import math
import os
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

import config
from calculo import eh_folga, relatorio_mensal
from relatorio import gerar_pdf

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

TIPOS_4 = ["Entrada", "Saída para almoço", "Volta do almoço", "Saída final"]
TIPOS_SAB = ["Entrada", "Saída final"]
TIPOS_JUST_FUNC = ["Atraso", "Falta", "Saída antecipada", "Outro"]
TIPOS_JUST_ADMIN = ["Atestado médico", "Declaração de comparecimento", "Falta justificada", "Atraso justificado",
                    "Saída antecipada autorizada", "Folga compensada", "Outro"]
NACIONAIS = [("01-01", "Confraternização Universal"), ("04-21", "Tiradentes"), ("05-01", "Dia do Trabalho"),
             ("09-07", "Independência do Brasil"), ("10-12", "Nossa Sra. Aparecida"), ("11-02", "Finados"),
             ("11-15", "Proclamação da República"), ("11-20", "Consciência Negra"), ("12-25", "Natal")]


# ======================= banco =======================
def db():
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS funcionarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL,
            cpf TEXT NOT NULL UNIQUE, valor_hora REAL NOT NULL DEFAULT 0, ativo INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS marcacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, funcionario_id INTEGER NOT NULL,
            data_hora TEXT NOT NULL, FOREIGN KEY (funcionario_id) REFERENCES funcionarios(id));
        CREATE INDEX IF NOT EXISTS idx_marc ON marcacoes(funcionario_id, data_hora);
        CREATE TABLE IF NOT EXISTS valores_hora (
            id INTEGER PRIMARY KEY AUTOINCREMENT, funcionario_id INTEGER NOT NULL,
            vigencia TEXT NOT NULL, valor REAL NOT NULL, UNIQUE (funcionario_id, vigencia));
        CREATE TABLE IF NOT EXISTS justificativas (
            id INTEGER PRIMARY KEY AUTOINCREMENT, funcionario_id INTEGER NOT NULL, data TEXT NOT NULL,
            tipo TEXT NOT NULL, motivo TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pendente',
            origem TEXT NOT NULL DEFAULT 'funcionario', criado_em TEXT NOT NULL,
            decidido_em TEXT, resposta TEXT);
        CREATE INDEX IF NOT EXISTS idx_just ON justificativas(funcionario_id, data);
        CREATE TABLE IF NOT EXISTS feriados (data TEXT PRIMARY KEY, descricao TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS fechamentos (ano_mes TEXT PRIMARY KEY, fechado_em TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS auditoria (
            id INTEGER PRIMARY KEY AUTOINCREMENT, quando TEXT NOT NULL, acao TEXT NOT NULL, detalhe TEXT);
        """)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(marcacoes)")}
        for col in ("lat", "lng", "precisao", "dist_m"):
            if col not in cols:
                c.execute(f"ALTER TABLE marcacoes ADD COLUMN {col} REAL")
        if "foto" not in cols:
            c.execute("ALTER TABLE marcacoes ADD COLUMN foto TEXT")
        # histórico de valor/hora para funcionários antigos
        c.execute("INSERT INTO valores_hora (funcionario_id, vigencia, valor) "
                  "SELECT id, '2000-01-01', valor_hora FROM funcionarios "
                  "WHERE id NOT IN (SELECT funcionario_id FROM valores_hora)")
        # feriados nacionais fixos do ano atual e do próximo, só na primeira vez
        if not c.execute("SELECT 1 FROM feriados LIMIT 1").fetchone():
            for ano in (date.today().year, date.today().year + 1):
                for md, nome in NACIONAIS:
                    c.execute("INSERT OR IGNORE INTO feriados VALUES (?, ?)", (f"{ano}-{md}", nome))
    limpar_fotos_antigas()


def limpar_fotos_antigas():
    dias = config.FOTOS_GUARDAR_DIAS
    if not dias or not os.path.isdir(config.FOTOS_DIR):
        return
    limite = time.time() - dias * 86400
    for raiz, _, arqs in os.walk(config.FOTOS_DIR):
        for n in arqs:
            p = os.path.join(raiz, n)
            if os.path.getmtime(p) < limite:
                os.remove(p)


def auditar(c, acao, detalhe=""):
    c.execute("INSERT INTO auditoria (quando, acao, detalhe) VALUES (?, ?, ?)",
              (datetime.now().replace(microsecond=0).isoformat(sep=" "), acao, detalhe))


# ======================= utilidades =======================
def decodificar_foto(txt):
    try:
        b = base64.b64decode(str(txt).split(",", 1)[-1], validate=True)
    except Exception:
        return None
    return b if b.startswith(b"\xff\xd8\xff") and len(b) <= 400_000 else None


def so_digitos(s):
    return re.sub(r"\D", "", str(s or ""))


def norm(s):
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", s).strip().lower()


def cpf_valido(cpf):
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for n in (9, 10):
        soma = sum(int(cpf[i]) * (n + 1 - i) for i in range(n))
        if int(cpf[n]) != (soma * 10 % 11) % 10:
            return False
    return True


@app.template_filter("cpf_mask")
def cpf_mask(cpf):
    return f"***.{cpf[3:6]}.{cpf[6:9]}-**" if cpf and len(cpf) == 11 else cpf


@app.template_filter("data_br")
def data_br(s):
    s = str(s or "")
    return f"{s[8:10]}/{s[5:7]}/{s[:4]}" if len(s) >= 10 else s


@app.template_filter("min_fmt")
def min_fmt(m):
    m = int(m or 0)
    return f"{m // 60}:{m % 60:02d}"


@app.template_filter("brl")
def brl(v):
    return "R$ " + f"{(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


_falhas = {}


def bloqueado(ip):
    agora = time.time()
    _falhas[ip] = [t for t in _falhas.get(ip, []) if agora - t < 600]
    return len(_falhas[ip]) >= 10


def distancia_m(lat1, lng1, lat2, lng2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def parse_mes(s):
    try:
        ano, mes = map(int, (s or date.today().strftime("%Y-%m")).split("-"))
        date(ano, mes, 1)
        return ano, mes
    except (ValueError, TypeError):
        abort(400, "Mês inválido.")


def hora_entrada(d):
    h, m = map(int, config.HORA_ENTRADA.split(":"))
    return datetime(d.year, d.month, d.day, h, m)


def autenticar(c, dados, ip):
    """Retorna (funcionario, None) ou (None, (resposta_json, status))."""
    cpf, nome = so_digitos(dados.get("cpf")), norm(dados.get("nome"))
    f = c.execute("SELECT * FROM funcionarios WHERE cpf=? AND ativo=1", (cpf,)).fetchone()
    if not f or len(nome) < 3 or not norm(f["nome"]).startswith(nome):
        _falhas.setdefault(ip, []).append(time.time())
        return None, (jsonify(ok=False, msg="Nome ou CPF incorretos."), 404)
    return f, None


def feriados_set(c):
    return {r["data"] for r in c.execute("SELECT data FROM feriados")}


def mes_fechado(c, ano_mes):
    r = c.execute("SELECT fechado_em FROM fechamentos WHERE ano_mes=?", (ano_mes,)).fetchone()
    return r["fechado_em"] if r else None


def valores_func(c, f):
    rows = c.execute("SELECT vigencia, valor FROM valores_hora WHERE funcionario_id=? ORDER BY vigencia",
                     (f["id"],)).fetchall()
    return [(r["vigencia"], r["valor"]) for r in rows] or [("2000-01-01", f["valor_hora"])]


def valor_em(vals, d):
    v = vals[0][1]
    for vig, val in vals:
        if vig <= d.isoformat():
            v = val
    return v


def marcacoes_do_mes(c, fid, ano, mes):
    ini = f"{ano}-{mes:02d}-01"
    fim = f"{ano + (mes == 12)}-{(mes % 12) + 1:02d}-01"
    return c.execute("SELECT id, data_hora, lat, lng, dist_m, foto FROM marcacoes WHERE funcionario_id=? "
                     "AND data_hora>=? AND data_hora<? ORDER BY data_hora", (fid, ini, fim)).fetchall()


def justificativas_do_mes(c, fid, ano, mes):
    ini, fim = f"{ano}-{mes:02d}-01", f"{ano}-{mes:02d}-31"
    return c.execute("SELECT * FROM justificativas WHERE funcionario_id=? AND data>=? AND data<=? "
                     "ORDER BY data, id", (fid, ini, fim)).fetchall()


def montar_relatorio(c, f, ano, mes):
    por_dia = defaultdict(list)
    for r in marcacoes_do_mes(c, f["id"], ano, mes):
        dt = datetime.fromisoformat(r["data_hora"])
        por_dia[dt.date()].append(dt)
    abonos = {}
    for j in justificativas_do_mes(c, f["id"], ano, mes):
        if j["status"] == "aprovada":
            d = date.fromisoformat(j["data"])
            abonos[d] = {"tipo": j["tipo"] if d not in abonos else abonos[d]["tipo"] + ", " + j["tipo"]}
    vals = valores_func(c, f)
    dias, t = relatorio_mensal(lambda d: valor_em(vals, d), por_dia, ano, mes,
                               feriados=feriados_set(c), abonos=abonos)
    return dias, t, valor_em(vals, date(ano, mes, calendar.monthrange(ano, mes)[1]))


def admin_required(f):
    @wraps(f)
    def w(*a, **k):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return f(*a, **k)
    return w


def volta(rota, **kw):
    return redirect(url_for(rota, **kw))


def bloqueio_mes(c, ano_mes, destino, **kw):
    """Se o mês estiver fechado, avisa e devolve o redirect; senão None."""
    if mes_fechado(c, ano_mes):
        flash(f"O mês {ano_mes[5:7]}/{ano_mes[:4]} está fechado. Reabra o mês para alterar.", "erro")
        return volta(destino, **kw)
    return None


# ======================= funcionários: tela de ponto =======================
@app.route("/")
def index():
    return render_template("ponto.html", loja=config.LOJA_NOME)


@app.post("/bater")
def bater():
    dados = request.get_json(silent=True) or {}
    ip = request.remote_addr or "?"
    if bloqueado(ip):
        return jsonify(ok=False, msg="Muitas tentativas incorretas. Aguarde 10 minutos."), 429
    lat, lng, prec, dist = None, None, None, None
    if config.LOJA_LAT is not None and config.LOJA_LNG is not None:
        try:
            lat, lng = float(dados["lat"]), float(dados["lng"])
            prec = float(dados.get("precisao") or 0)
        except (KeyError, TypeError, ValueError):
            return jsonify(ok=False, msg="Não foi possível obter sua localização. Ative o GPS e permita o acesso."), 400
        if prec > config.PRECISAO_MAX_METROS:
            return jsonify(ok=False, msg=f"GPS impreciso (±{prec:.0f} m). Vá para um local aberto e tente de novo."), 400
        dist = distancia_m(lat, lng, config.LOJA_LAT, config.LOJA_LNG)
        if dist > config.RAIO_METROS:
            return jsonify(ok=False, msg=f"Você está a {dist:.0f} m da loja. O ponto só pode ser batido na loja."), 403
    with db() as c:
        f, erro = autenticar(c, dados, ip)
        if erro:
            return erro
        agora = datetime.now().replace(microsecond=0)
        hoje = agora.strftime("%Y-%m-%d")
        if mes_fechado(c, hoje[:7]):
            return jsonify(ok=False, msg="Este mês já foi fechado. Fale com o responsável."), 403
        marcs = [datetime.fromisoformat(r["data_hora"]) for r in c.execute(
            "SELECT data_hora FROM marcacoes WHERE funcionario_id=? AND substr(data_hora,1,10)=? ORDER BY data_hora",
            (f["id"], hoje))]
        foto_bytes = decodificar_foto(dados.get("foto")) if dados.get("foto") else None
        if config.FOTO_OBRIGATORIA and not foto_bytes:
            return jsonify(ok=False, msg="Não foi possível capturar a foto. Libere a câmera e tente de novo."), 400
        tipos = TIPOS_SAB if agora.weekday() == 5 else TIPOS_4
        if len(marcs) >= len(tipos):
            return jsonify(ok=False, msg=f"{f['nome']}, todas as batidas de hoje já foram registradas."), 409
        if marcs and (agora - marcs[-1]).total_seconds() < 60:
            return jsonify(ok=False, msg="Aguarde 1 minuto para bater novamente."), 429
        foto_rel = None
        if foto_bytes:
            foto_rel = os.path.join(agora.strftime("%Y-%m"), f"{f['id']}_{agora.strftime('%Y%m%d_%H%M%S')}.jpg")
            os.makedirs(os.path.join(config.FOTOS_DIR, agora.strftime("%Y-%m")), exist_ok=True)
            with open(os.path.join(config.FOTOS_DIR, foto_rel), "wb") as fh:
                fh.write(foto_bytes)
        c.execute("INSERT INTO marcacoes (funcionario_id, data_hora, lat, lng, precisao, dist_m, foto) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?)", (f["id"], agora.isoformat(sep=" "), lat, lng, prec, dist, foto_rel))
        resp = dict(ok=True, nome=f["nome"], tipo=tipos[len(marcs)], hora=agora.strftime("%H:%M:%S"))
        if not marcs and not eh_folga(agora.date(), feriados_set(c)):
            atraso = int((agora - hora_entrada(agora.date())).total_seconds() // 60)
            if atraso > config.TOLERANCIA_MIN:
                resp["atraso_min"] = atraso
    return jsonify(resp)


@app.route("/justificar")
def justificar_pagina():
    return render_template("justificar.html", loja=config.LOJA_NOME, tipos=TIPOS_JUST_FUNC,
                           hoje=date.today().isoformat(), minimo=(date.today() - timedelta(days=31)).isoformat())


@app.post("/justificar")
def justificar():
    dados = request.get_json(silent=True) or {}
    ip = request.remote_addr or "?"
    if bloqueado(ip):
        return jsonify(ok=False, msg="Muitas tentativas incorretas. Aguarde 10 minutos."), 429
    try:
        d = date.fromisoformat(str(dados.get("data")))
    except ValueError:
        return jsonify(ok=False, msg="Data inválida."), 400
    hoje = date.today()
    if d > hoje or (hoje - d).days > 31:
        return jsonify(ok=False, msg="Só é possível justificar os últimos 31 dias."), 400
    tipo, motivo = str(dados.get("tipo")), str(dados.get("motivo") or "").strip()
    if tipo not in TIPOS_JUST_FUNC:
        return jsonify(ok=False, msg="Escolha o tipo da justificativa."), 400
    if not 5 <= len(motivo) <= 500:
        return jsonify(ok=False, msg="Descreva o motivo (entre 5 e 500 caracteres)."), 400
    with db() as c:
        f, erro = autenticar(c, dados, ip)
        if erro:
            return erro
        if mes_fechado(c, d.strftime("%Y-%m")):
            return jsonify(ok=False, msg="Esse mês já foi fechado. Fale com o responsável."), 403
        if c.execute("SELECT COUNT(*) n FROM justificativas WHERE funcionario_id=? AND status='pendente'",
                     (f["id"],)).fetchone()["n"] >= 5:
            return jsonify(ok=False, msg="Você já tem 5 justificativas aguardando análise."), 429
        c.execute("INSERT INTO justificativas (funcionario_id, data, tipo, motivo, origem, criado_em) "
                  "VALUES (?, ?, ?, ?, 'funcionario', ?)",
                  (f["id"], d.isoformat(), tipo, motivo, datetime.now().replace(microsecond=0).isoformat(sep=" ")))
    return jsonify(ok=True, msg=f"{f['nome']}, sua justificativa foi enviada e será analisada pelo responsável.")


# ======================= admin: acesso =======================
@app.route("/admin/login", methods=["GET", "POST"])
def login():
    erro = None
    if request.method == "POST":
        if request.form.get("senha") == config.ADMIN_SENHA:
            session["admin"] = True
            return volta("admin_hoje")
        erro = "Senha incorreta."
    return render_template("admin_login.html", erro=erro)


@app.route("/admin/logout")
def logout():
    session.clear()
    return volta("login")


# ======================= admin: hoje =======================
def status_hoje(c):
    hoje, agora = date.today(), datetime.now()
    fer = feriados_set(c)
    linhas = []
    for f in c.execute("SELECT * FROM funcionarios WHERE ativo=1 ORDER BY nome"):
        ms = [datetime.fromisoformat(r["data_hora"]) for r in c.execute(
            "SELECT data_hora FROM marcacoes WHERE funcionario_id=? AND substr(data_hora,1,10)=? ORDER BY data_hora",
            (f["id"], hoje.isoformat()))]
        n, sab = len(ms), hoje.weekday() == 5
        atraso = 0
        if ms:
            atraso = max(0, int((ms[0] - hora_entrada(hoje)).total_seconds() // 60))
        limite = hora_entrada(hoje) + timedelta(minutes=config.TOLERANCIA_MIN)
        if n == 0:
            if eh_folga(hoje, fer):
                st, cor = "Folga", "cinza"
            elif agora > limite:
                st, cor = "Ainda não chegou (atrasado)", "vermelho"
            else:
                st, cor = "Ainda não chegou", "cinza"
        elif n == 1:
            st, cor = "Trabalhando", "verde"
        elif n == 2:
            st, cor = ("Encerrou o dia", "cinza") if sab else ("No almoço", "amarelo")
        elif n == 3:
            st, cor = "Voltou do almoço", "verde"
        else:
            st, cor = "Encerrou o dia", "cinza"
        linhas.append({"nome": f["nome"], "status": st, "cor": cor, "batidas": [m.strftime("%H:%M") for m in ms],
                       "atraso": atraso if atraso > config.TOLERANCIA_MIN else 0})
    return linhas


@app.route("/admin")
@admin_required
def admin_hoje():
    with db() as c:
        status = status_hoje(c)
        pend = c.execute("SELECT j.*, f.nome FROM justificativas j JOIN funcionarios f ON f.id=j.funcionario_id "
                         "WHERE j.status='pendente' ORDER BY j.criado_em").fetchall()
    return render_template("admin_hoje.html", pagina="hoje", status=status, pend=pend, hoje=date.today())


@app.post("/admin/justificativa/<int:jid>/decidir")
@admin_required
def decidir(jid):
    acao = request.form.get("acao")
    with db() as c:
        j = c.execute("SELECT j.*, f.nome FROM justificativas j JOIN funcionarios f ON f.id=j.funcionario_id "
                      "WHERE j.id=?", (jid,)).fetchone()
        if not j or acao not in ("aprovada", "rejeitada"):
            abort(400)
        b = bloqueio_mes(c, j["data"][:7], "admin_hoje")
        if b:
            return b
        c.execute("UPDATE justificativas SET status=?, resposta=?, decidido_em=? WHERE id=?",
                  (acao, request.form.get("resposta", "").strip()[:300],
                   datetime.now().replace(microsecond=0).isoformat(sep=" "), jid))
        auditar(c, f"Justificativa {acao}", f"{j['nome']} - {j['data']} - {j['tipo']}")
    flash("Justificativa aprovada: a falta/atraso do dia será abonado." if acao == "aprovada"
          else "Justificativa rejeitada.", "ok")
    return redirect(request.referrer or url_for("admin_hoje"))


# ======================= admin: funcionários =======================
@app.route("/admin/funcionarios")
@admin_required
def admin_funcionarios():
    with db() as c:
        itens = []
        for f in c.execute("SELECT * FROM funcionarios ORDER BY ativo DESC, nome").fetchall():
            vals = valores_func(c, f)
            itens.append({"f": f, "valor": valor_em(vals, date.today()), "hist": list(reversed(vals))})
    return render_template("admin_funcionarios.html", pagina="func", itens=itens)


@app.post("/admin/funcionario")
@admin_required
def novo_funcionario():
    cpf, nome = so_digitos(request.form["cpf"]), request.form["nome"].strip()
    try:
        valor = float(request.form["valor_hora"].replace(",", "."))
    except ValueError:
        valor = -1
    if not cpf_valido(cpf) or len(nome) < 3 or valor < 0:
        flash("Confira os dados: nome, CPF válido e valor da hora.", "erro")
        return volta("admin_funcionarios")
    try:
        with db() as c:
            cur = c.execute("INSERT INTO funcionarios (nome, cpf, valor_hora) VALUES (?, ?, ?)", (nome, cpf, valor))
            c.execute("INSERT INTO valores_hora (funcionario_id, vigencia, valor) VALUES (?, '2000-01-01', ?)",
                      (cur.lastrowid, valor))
            auditar(c, "Funcionário cadastrado", nome)
    except sqlite3.IntegrityError:
        flash("Já existe funcionário com esse CPF.", "erro")
        return volta("admin_funcionarios")
    flash(f"{nome} cadastrado(a).", "ok")
    return volta("admin_funcionarios")


@app.post("/admin/funcionario/<int:fid>/editar")
@admin_required
def editar_funcionario(fid):
    nome = request.form.get("nome", "").strip()
    if len(nome) < 3:
        flash("Nome inválido.", "erro")
        return volta("admin_funcionarios")
    with db() as c:
        antigo = c.execute("SELECT nome FROM funcionarios WHERE id=?", (fid,)).fetchone()
        c.execute("UPDATE funcionarios SET nome=? WHERE id=?", (nome, fid))
        if antigo and antigo["nome"] != nome:
            auditar(c, "Nome alterado", f"{antigo['nome']} -> {nome}")
    flash("Nome atualizado.", "ok")
    return volta("admin_funcionarios")


@app.post("/admin/funcionario/<int:fid>/valor")
@admin_required
def reajustar(fid):
    try:
        valor = float(request.form["valor"].replace(",", "."))
        vig = date.fromisoformat(request.form["vigencia"])
    except (ValueError, KeyError):
        flash("Informe o novo valor e a data de início.", "erro")
        return volta("admin_funcionarios")
    with db() as c:
        f = c.execute("SELECT * FROM funcionarios WHERE id=?", (fid,)).fetchone()
        fechado = c.execute("SELECT 1 FROM fechamentos WHERE ano_mes>=?", (vig.strftime("%Y-%m"),)).fetchone()
        if not f or valor < 0:
            abort(400)
        if fechado:
            flash("Há mês fechado a partir dessa data. Reabra o mês antes de alterar o valor retroativamente.", "erro")
            return volta("admin_funcionarios")
        c.execute("INSERT OR REPLACE INTO valores_hora (funcionario_id, vigencia, valor) VALUES (?, ?, ?)",
                  (fid, vig.isoformat(), valor))
        c.execute("UPDATE funcionarios SET valor_hora=? WHERE id=?", (valor_em(valores_func(c, f), date.today()), fid))
        auditar(c, "Valor da hora alterado", f"{f['nome']}: R$ {valor:.2f} a partir de {vig.isoformat()}")
    flash("Novo valor da hora registrado. Os meses anteriores continuam com o valor antigo.", "ok")
    return volta("admin_funcionarios")


@app.post("/admin/funcionario/<int:fid>/alternar")
@admin_required
def alternar(fid):
    with db() as c:
        c.execute("UPDATE funcionarios SET ativo = 1 - ativo WHERE id=?", (fid,))
        f = c.execute("SELECT nome, ativo FROM funcionarios WHERE id=?", (fid,)).fetchone()
        auditar(c, "Funcionário ativado" if f["ativo"] else "Funcionário desativado", f["nome"])
    return volta("admin_funcionarios")


# ======================= admin: relatório do funcionário =======================
@app.route("/admin/relatorio")
@admin_required
def admin_relatorio():
    mes_str = request.args.get("mes") or date.today().strftime("%Y-%m")
    ano, mes = parse_mes(mes_str)
    fid = request.args.get("f", type=int)
    ctx = dict(pagina="rel", mes=mes_str, fid=fid, marcs=[], justs=[], t=None, fechado=None,
               tipos=TIPOS_JUST_ADMIN)
    with db() as c:
        ctx["funcs"] = c.execute("SELECT * FROM funcionarios ORDER BY ativo DESC, nome").fetchall()
        ctx["fechado"] = mes_fechado(c, mes_str)
        if fid:
            f = c.execute("SELECT * FROM funcionarios WHERE id=?", (fid,)).fetchone()
            if not f:
                abort(404)
            ctx["marcs"] = marcacoes_do_mes(c, fid, ano, mes)
            ctx["justs"] = justificativas_do_mes(c, fid, ano, mes)
            ctx["t"] = montar_relatorio(c, f, ano, mes)[1]
    return render_template("admin_relatorio.html", **ctx)


@app.route("/admin/relatorio/<int:fid>/<mes_str>.pdf")
@admin_required
def relatorio_pdf(fid, mes_str):
    ano, mes = parse_mes(mes_str)
    with db() as c:
        f = c.execute("SELECT * FROM funcionarios WHERE id=?", (fid,)).fetchone()
        if not f:
            abort(404)
        dias, t, v = montar_relatorio(c, f, ano, mes)
        fechado = mes_fechado(c, mes_str)
    pdf = gerar_pdf(f, ano, mes, dias, t, valor_hora=v, fechado_em=fechado)
    return send_file(pdf, mimetype="application/pdf", download_name=f"ponto_{f['nome']}_{mes_str}.pdf")


@app.post("/admin/marcacao")
@admin_required
def add_marcacao():
    fid = request.form.get("funcionario_id", type=int)
    try:
        dh = datetime.fromisoformat(request.form["data_hora"]).replace(second=0)
    except (ValueError, KeyError):
        abort(400)
    with db() as c:
        b = bloqueio_mes(c, dh.strftime("%Y-%m"), "admin_relatorio", f=fid, mes=dh.strftime("%Y-%m"))
        if b:
            return b
        c.execute("INSERT INTO marcacoes (funcionario_id, data_hora) VALUES (?, ?)", (fid, dh.isoformat(sep=" ")))
        nome = c.execute("SELECT nome FROM funcionarios WHERE id=?", (fid,)).fetchone()["nome"]
        auditar(c, "Marcação manual adicionada", f"{nome} - {dh.isoformat(sep=' ')}")
    return volta("admin_relatorio", f=fid, mes=dh.strftime("%Y-%m"))


@app.post("/admin/marcacao/<int:mid>/excluir")
@admin_required
def del_marcacao(mid):
    with db() as c:
        r = c.execute("SELECT m.funcionario_id, m.data_hora, m.foto, f.nome FROM marcacoes m "
                      "JOIN funcionarios f ON f.id=m.funcionario_id WHERE m.id=?", (mid,)).fetchone()
        if not r:
            abort(404)
        mes = r["data_hora"][:7]
        b = bloqueio_mes(c, mes, "admin_relatorio", f=r["funcionario_id"], mes=mes)
        if b:
            return b
        c.execute("DELETE FROM marcacoes WHERE id=?", (mid,))
        auditar(c, "Marcação excluída", f"{r['nome']} - {r['data_hora']}")
    if r["foto"]:
        try:
            os.remove(os.path.join(config.FOTOS_DIR, r["foto"]))
        except OSError:
            pass
    return volta("admin_relatorio", f=r["funcionario_id"], mes=mes)


@app.route("/admin/foto/<int:mid>")
@admin_required
def foto(mid):
    with db() as c:
        r = c.execute("SELECT foto FROM marcacoes WHERE id=?", (mid,)).fetchone()
    if not r or not r["foto"]:
        abort(404)
    base = os.path.realpath(config.FOTOS_DIR)
    p = os.path.realpath(os.path.join(base, r["foto"]))
    if not p.startswith(base + os.sep) or not os.path.exists(p):
        abort(404)
    return send_file(p, mimetype="image/jpeg")


@app.post("/admin/abono")
@admin_required
def novo_abono():
    fid = request.form.get("funcionario_id", type=int)
    tipo, motivo = request.form.get("tipo"), request.form.get("motivo", "").strip()[:500]
    try:
        d = date.fromisoformat(request.form["data"])
    except (ValueError, KeyError):
        abort(400)
    if tipo not in TIPOS_JUST_ADMIN:
        abort(400)
    mes = d.strftime("%Y-%m")
    with db() as c:
        b = bloqueio_mes(c, mes, "admin_relatorio", f=fid, mes=mes)
        if b:
            return b
        agora = datetime.now().replace(microsecond=0).isoformat(sep=" ")
        c.execute("INSERT INTO justificativas (funcionario_id, data, tipo, motivo, status, origem, criado_em, decidido_em) "
                  "VALUES (?, ?, ?, ?, 'aprovada', 'admin', ?, ?)", (fid, d.isoformat(), tipo, motivo or tipo, agora, agora))
        nome = c.execute("SELECT nome FROM funcionarios WHERE id=?", (fid,)).fetchone()["nome"]
        auditar(c, "Abono lançado", f"{nome} - {d.isoformat()} - {tipo}")
    flash("Abono lançado: faltas/atrasos desse dia deixam de ser descontados.", "ok")
    return volta("admin_relatorio", f=fid, mes=mes)


@app.post("/admin/justificativa/<int:jid>/excluir")
@admin_required
def del_justificativa(jid):
    with db() as c:
        j = c.execute("SELECT j.*, f.nome FROM justificativas j JOIN funcionarios f ON f.id=j.funcionario_id "
                      "WHERE j.id=?", (jid,)).fetchone()
        if not j:
            abort(404)
        mes = j["data"][:7]
        b = bloqueio_mes(c, mes, "admin_relatorio", f=j["funcionario_id"], mes=mes)
        if b:
            return b
        c.execute("DELETE FROM justificativas WHERE id=?", (jid,))
        auditar(c, "Justificativa excluída", f"{j['nome']} - {j['data']} - {j['tipo']} ({j['status']})")
    return volta("admin_relatorio", f=j["funcionario_id"], mes=mes)


@app.post("/admin/mes/<acao>")
@admin_required
def fechar_mes(acao):
    mes_str = request.form.get("mes", "")
    parse_mes(mes_str)
    fid = request.form.get("f", type=int)
    if acao not in ("fechar", "reabrir"):
        abort(404)
    with db() as c:
        if acao == "fechar":
            if mes_str > date.today().strftime("%Y-%m"):
                flash("Não é possível fechar um mês futuro.", "erro")
            else:
                c.execute("INSERT OR IGNORE INTO fechamentos VALUES (?, ?)",
                          (mes_str, datetime.now().replace(microsecond=0).isoformat(sep=" ")))
                auditar(c, "Mês fechado", mes_str)
                flash(f"Mês {mes_str[5:7]}/{mes_str[:4]} fechado. Marcações e justificativas ficam travadas.", "ok")
        else:
            c.execute("DELETE FROM fechamentos WHERE ano_mes=?", (mes_str,))
            auditar(c, "Mês reaberto", mes_str)
            flash(f"Mês {mes_str[5:7]}/{mes_str[:4]} reaberto.", "ok")
    return volta("admin_relatorio", f=fid, mes=mes_str) if fid else volta("admin_folha", mes=mes_str)


# ======================= admin: folha do mês (todos) =======================
@app.route("/admin/folha")
@admin_required
def admin_folha():
    mes_str = request.args.get("mes") or date.today().strftime("%Y-%m")
    ano, mes = parse_mes(mes_str)
    linhas, tot = [], defaultdict(float)
    with db() as c:
        for f in c.execute("SELECT * FROM funcionarios ORDER BY nome").fetchall():
            tem = marcacoes_do_mes(c, f["id"], ano, mes)
            if not f["ativo"] and not tem:
                continue
            t = montar_relatorio(c, f, ano, mes)[1]
            linhas.append({"f": f, "t": t})
            for k in ("trabalhado", "extra50", "extra100", "falta", "abonado", "valor_extras", "desconto", "saldo"):
                tot[k] += t[k]
        fechado = mes_fechado(c, mes_str)
    return render_template("admin_folha.html", pagina="folha", mes=mes_str, linhas=linhas, tot=tot, fechado=fechado)


# ======================= admin: feriados e auditoria =======================
@app.route("/admin/feriados")
@admin_required
def admin_feriados():
    ano = request.args.get("ano", type=int) or date.today().year
    with db() as c:
        lista = c.execute("SELECT * FROM feriados WHERE substr(data,1,4)=? ORDER BY data", (str(ano),)).fetchall()
    return render_template("admin_feriados.html", pagina="fer", ano=ano, lista=lista)


@app.post("/admin/feriados")
@admin_required
def add_feriado():
    ano = request.form.get("ano", type=int) or date.today().year
    try:
        d = date.fromisoformat(request.form["data"])
    except (ValueError, KeyError):
        flash("Data inválida.", "erro")
        return volta("admin_feriados", ano=ano)
    desc = request.form.get("descricao", "").strip()[:80] or "Feriado"
    with db() as c:
        c.execute("INSERT OR REPLACE INTO feriados VALUES (?, ?)", (d.isoformat(), desc))
        auditar(c, "Feriado cadastrado", f"{d.isoformat()} - {desc}")
    return volta("admin_feriados", ano=d.year)


@app.post("/admin/feriados/nacionais")
@admin_required
def feriados_nacionais():
    ano = request.form.get("ano", type=int) or date.today().year
    with db() as c:
        for md, nome in NACIONAIS:
            c.execute("INSERT OR IGNORE INTO feriados VALUES (?, ?)", (f"{ano}-{md}", nome))
        auditar(c, "Feriados nacionais fixos adicionados", str(ano))
    flash(f"Feriados nacionais fixos de {ano} adicionados. Carnaval, Sexta-feira Santa, Corpus Christi e feriados "
          f"estaduais/municipais precisam ser cadastrados à mão.", "ok")
    return volta("admin_feriados", ano=ano)


@app.post("/admin/feriados/<data>/excluir")
@admin_required
def del_feriado(data):
    with db() as c:
        c.execute("DELETE FROM feriados WHERE data=?", (data,))
        auditar(c, "Feriado removido", data)
    return volta("admin_feriados", ano=data[:4])


@app.route("/admin/auditoria")
@admin_required
def admin_auditoria():
    with db() as c:
        regs = c.execute("SELECT * FROM auditoria ORDER BY id DESC LIMIT 200").fetchall()
    return render_template("admin_auditoria.html", pagina="aud", regs=regs)


@app.route("/manifest.webmanifest")
def manifest():
    return jsonify(name=f"Ponto - {config.LOJA_NOME}", short_name="Ponto", start_url="/", display="standalone",
                   background_color="#010066", theme_color="#010066",
                   icons=[{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                          {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"}])


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
