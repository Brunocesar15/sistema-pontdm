import os

LOJA_NOME = "Dasdores Móveis e Eletros"
DB_PATH = os.path.join(os.path.dirname(__file__), "ponto.db")
ADMIN_SENHA = os.environ.get("PONTO_ADMIN", "root")   # troque!
SECRET_KEY = os.environ.get("PONTO_SECRET", "adm@123")

# Jornada LÍQUIDA prevista por dia da semana (0=segunda ... 6=domingo), em minutos.
# Seg-sex: 08:00-18:00 = 10h menos 1h de almoço = 9h. Sábado: 08:00-12:00 = 4h.
ALMOCO_MIN = 60
JORNADA_MIN = {0: 600 - ALMOCO_MIN, 1: 600 - ALMOCO_MIN, 2: 600 - ALMOCO_MIN,
               3: 600 - ALMOCO_MIN, 4: 600 - ALMOCO_MIN, 5: 240, 6: 0}

# Tolerância diária: se a diferença (extra ou falta) for de até 10 min, ignora.
# Se passar de 10 min, conta o tempo TODO (regra do art. 58 §1º da CLT).
TOLERANCIA_MIN = 10

ADICIONAL_EXTRA = 0.50          # 50% em dias úteis e sábado
ADICIONAL_DOMINGO_FERIADO = 1.00  # 100% em domingo e feriado

# Feriados são cadastrados no painel admin (menu "Feriados"): dias trabalhados neles contam como extra de 100%.

# Horário previsto de entrada (usado para avisar atraso na hora da batida e no painel "Hoje").
HORA_ENTRADA = "08:00"

# ---- Geolocalização (cerca virtual da loja) -----4.169519991209283, -42.89281460899666
# Coordenadas da loja: abra o Google Maps, clique com o botão direito no local da loja
# e copie os dois números (latitude, longitude). Deixe None para DESATIVAR a verificação.
LOJA_LAT = -4.169519991209283    # ex: -4.169519991209283
LOJA_LNG = -42.89281460899666     # ex: -42.89281460899666
RAIO_METROS = 100            # distância máxima da loja para aceitar a batida
PRECISAO_MAX_METROS = 150    # se o GPS informar precisão pior que isso, pede para tentar de novo

# ---- Foto (selfie) na batida ----
FOTO_OBRIGATORIA = True      # True: só registra o ponto com foto (o navegador precisa liberar a câmera)
FOTOS_DIR = os.path.join(os.path.dirname(__file__), "fotos")   # fora da pasta pública
FOTOS_GUARDAR_DIAS = 180     # apaga fotos mais antigas que isso ao iniciar; None = nunca apagar
