import psutil
import time
import platform
import socket
import os
import uuid 
import mysql.connector

from statistics import linear_regression
from slack_disco import notificar_disco


# ==========================================
# CONFIGURAÇÕES
# ==========================================

SISTEMA = platform.system()
HOSTNAME = os.getenv("HOSTNAME_MAQUINA", socket.gethostname())  

INTERVALO = 5
HISTORICO_MINIMO = 300
INTERVALO_PREVISAO = 60

if SISTEMA == "Windows":

    DISCO = "C:\\"

elif SISTEMA == "Linux":

    DISCO = "/"

else:

    raise SystemExit(
        "Sistema operacional não suportado."
    )

DISCO = os.getenv("DISCO_MONITORADO", DISCO)


# ==========================================
# CONEXÃO COM MYSQL
# ==========================================

senha = os.getenv("DB_PASSWORD")

if senha is None:

    raise SystemExit(
        "Configure a variável DB_PASSWORD "
        "no sistema operacional."
    )

conexao = None
cursor = None


# ==========================================
# CONVERSÃO PARA GB
# ==========================================

def converter_gb(valor):

    return valor / (1000 ** 3)


# ==========================================
# OBTER MAC ADDRESS DA MÁQUINA
# ==========================================

def obter_lista_macs():  

    macs_ativos = []
    macs_secundarios = []
    stats = psutil.net_if_stats()

    for nome_interface, enderecos in psutil.net_if_addrs().items():
        if nome_interface.lower().startswith("lo"):
            continue

        esta_ativa = stats[nome_interface].isup if nome_interface in stats else False

        for endereco in enderecos:
            if endereco.family == psutil.AF_LINK:
                mac = endereco.address.replace("-", ":").strip().upper()
                if len(mac) == 17 and mac not in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
                    if esta_ativa and not mac.startswith("0A:00:27"):
                        if mac not in macs_ativos:
                            macs_ativos.append(mac)
                    else:
                        if mac not in macs_secundarios:
                            macs_secundarios.append(mac)

    lista_final = macs_ativos + macs_secundarios
    if not lista_final:
        mac_numero = uuid.getnode()
        mac_fallback = ":".join(["{:02X}".format((mac_numero >> (i * 8)) & 0xFF) for i in range(5, -1, -1)])
        lista_final.append(mac_fallback)

    return lista_final


MAC_IDENTIFICADO = obter_lista_macs()[0]  

# ==========================================
# IDENTIFICAR MÁQUINA AUTOMATICAMENTE
# ==========================================

def identificar_maquina():  

    global MAC_IDENTIFICADO
    lista_macs = obter_lista_macs()

    for mac_item in lista_macs:
        mac_limpo = mac_item.replace(":", "").replace("-", "")
        cursor.execute("""

            SELECT m.id, c.id, m.mac_address

            FROM maquina m

            JOIN configuracao cfg
                ON cfg.fk_maquina = m.id

            JOIN componente c
                ON c.id = cfg.fk_componente

            JOIN tipo_componente tc
                ON tc.id = c.fk_tipoComponente

            WHERE REPLACE(REPLACE(UPPER(m.mac_address), ':', ''), '-', '') = %s
              AND tc.tipo = 'Disco'
              AND m.ativo = 1

        """, (mac_limpo,))

        resultados_mac = cursor.fetchall()

        if len(resultados_mac) == 1:
            MAC_IDENTIFICADO = resultados_mac[0][2]
            return resultados_mac[0][0], resultados_mac[0][1]

        if len(resultados_mac) > 1:
            raise ValueError(
                f"Mais de uma configuração de disco encontrada para o MAC {mac_item}."
            )

    
    cursor.execute("""

        SELECT m.id, c.id

        FROM maquina m

        JOIN configuracao cfg
            ON cfg.fk_maquina = m.id

        JOIN componente c
            ON c.id = cfg.fk_componente

        JOIN tipo_componente tc
            ON tc.id = c.fk_tipoComponente

        WHERE m.hostname = %s
          AND tc.tipo = 'Disco'
          AND m.ativo = 1

    """, (HOSTNAME,))

    resultados = cursor.fetchall()

    if len(resultados) == 0:

        raise ValueError(
            f"Máquina (MAC {lista_macs[0]} / Hostname {HOSTNAME}) não cadastrada "
            "ou sem configuração de disco."
        )

    if len(resultados) > 1:

        raise ValueError(
            "Mais de uma configuração encontrada "
            "para esta máquina."
        )

    return resultados[0]


# ==========================================
# CONSULTAR LIMITES DE ALERTA
# ==========================================

def consultar_limites():

    cursor.execute("""

        SELECT
            da.valor_limite,
            dc.valor_limite

        FROM componente c

        JOIN definicao_alerta da
            ON da.id = c.fk_definicaoAlerta

        LEFT JOIN definicao_alerta dc
            ON dc.id = c.fk_definicaoAlertaCritico

        WHERE c.id = %s

    """, (FK_COMPONENTE,))

    linha = cursor.fetchone()

    if not linha or linha[0] is None:

        return None, None

    alerta, critico = linha

    return (

        float(alerta),

        float(critico)
        if critico is not None
        else None
    )


# ==========================================
# INSERIR CAPTURAS
# ==========================================

def inserir_captura(
    total,
    utilizado,
    livre,
    percentual
):

    cursor.execute("""

        INSERT INTO leitura_disco (

            capacidade_total,
            espaco_utilizado,
            espaco_livre,
            percentual_ocupacao,
            data_hora,
            fk_maquina,
            fk_componente
        )

        VALUES (

            %s, %s, %s, %s,

            UTC_TIMESTAMP(),

            %s, %s
        )

    """, (

        total,
        utilizado,
        livre,
        percentual,
        FK_MAQUINA,
        FK_COMPONENTE
    ))


# ==========================================
# PREVISÃO DE ESGOTAMENTO
# ==========================================

def calcular_previsao(livre):

    if livre <= 0:

        return 0

    cursor.execute("""

        SELECT
            data_hora,
            espaco_utilizado

        FROM leitura_disco

        WHERE fk_maquina = %s

          AND fk_componente = %s

          AND data_hora >=
              UTC_TIMESTAMP() - INTERVAL 7 DAY

        ORDER BY data_hora ASC

    """, (

        FK_MAQUINA,
        FK_COMPONENTE
    ))

    historico = cursor.fetchall()

    if len(historico) < 2:

        return None

    primeira_data = historico[0][0]
    ultima_data = historico[-1][0]

    tempo_monitorado = (

        ultima_data - primeira_data

    ).total_seconds()

    if tempo_monitorado < HISTORICO_MINIMO:

        return None

    dias = [

        (
            registro[0] - primeira_data
        ).total_seconds() / 86400

        for registro in historico
    ]

    valores = [

        float(registro[1])

        for registro in historico
    ]

    regressao = linear_regression(
        dias,
        valores
    )

    crescimento_diario = regressao.slope

    if crescimento_diario <= 0:

        return None

    return round(
        livre / crescimento_diario,
        2
    )


# ==========================================
# CLASSIFICAR OCUPAÇÃO
# ==========================================

def classificar_ocupacao(
    percentual,
    alerta,
    critico
):

    if alerta is None:

        return "Sem limite definido"

    if critico is not None and alerta >= critico:

        return "Sem limite definido"

    if critico is not None and percentual >= critico:

        return "Crítico"

    if percentual >= alerta:

        return "Atenção"

    return "Normal"


# ==========================================
# MONITORAMENTO
# ==========================================

try:

    conexao = mysql.connector.connect(

        host=os.getenv("DB_HOST", "localhost"),

        port=int(os.getenv("DB_PORT", "3306")),

        user=os.getenv("DB_USER", "root"),

        password=senha,

        database=os.getenv("DB_NAME", "aquashield"), 

        autocommit=True,

        connection_timeout=10
    )

    cursor = conexao.cursor()

    FK_MAQUINA, FK_COMPONENTE = identificar_maquina()

    limite_alerta, limite_critico = consultar_limites()

    print("Conexão com MySQL realizada com sucesso!")
    print(f"Máquina identificada: {HOSTNAME} (MAC: {MAC_IDENTIFICADO})") 
    print(f"ID da máquina: {FK_MAQUINA}")
    print(f"ID do componente: {FK_COMPONENTE}")
    print(f"Sistema operacional: {SISTEMA}")
    print(f"Disco monitorado: {DISCO}")

    previsao = None
    ultima_previsao = None

    while True:

        disco = psutil.disk_usage(DISCO)

        total = converter_gb(disco.total)
        utilizado = converter_gb(disco.used)
        livre = converter_gb(disco.free)
        percentual = disco.percent


        # ==========================================
        # SALVAR CAPTURA NO MYSQL
        # ==========================================

        inserir_captura(

            total,
            utilizado,
            livre,
            percentual
        )


        # ==========================================
        # ATUALIZAR PREVISÃO E LIMITES
        # ==========================================

        agora = time.monotonic()

        if (

            ultima_previsao is None

            or agora - ultima_previsao >= INTERVALO_PREVISAO

        ):

            previsao = calcular_previsao(livre)

            limite_alerta, limite_critico = consultar_limites()

            ultima_previsao = agora


        # ==========================================
        # CLASSIFICAR OCUPAÇÃO
        # ==========================================

        status = classificar_ocupacao(

            percentual,
            limite_alerta,
            limite_critico
        )


        # ==========================================
        # INTEGRAÇÃO COM SLACK
        # ==========================================

        limite = (

            limite_critico

            if status == "Crítico"

            else limite_alerta
        )

        notificar_disco(

            FK_MAQUINA,

            FK_COMPONENTE,

            HOSTNAME,

            "Ocupação do disco",

            status,

            f"{percentual:.2f}% | {livre:.2f} GB livres",

            f"{limite:g}%"
            if limite is not None
            else "Sem limite definido",

            "Verificar o armazenamento, liberar espaço "
            "com segurança ou ampliar a capacidade."
        )


        # ==========================================
        # EXIBIR INFORMAÇÕES NO TERMINAL
        # ==========================================

        print("----------------------------------------")

        print(f"Capacidade total: {total:.2f} GB")

        print(f"Espaço utilizado: {utilizado:.2f} GB")

        print(f"Espaço livre: {livre:.2f} GB")

        print(f"Ocupação: {percentual}%")

        if previsao is not None:

            print(
                f"Previsão de esgotamento: {previsao} dias"
            )

        else:

            print(
                "Previsão: histórico insuficiente "
                "ou sem crescimento"
            )

        print(f"Status: {status}")

        print("Captura salva no MySQL!")

        print("----------------------------------------")

        time.sleep(INTERVALO)


except KeyboardInterrupt:

    print("\nMonitoramento encerrado.")


except mysql.connector.Error as erro:

    print(f"Erro no MySQL: {erro}")


except (OSError, ValueError) as erro:

    print(f"Erro no monitoramento: {erro}")


finally:

    if cursor is not None:

        cursor.close()

    if conexao is not None:

        conexao.close()

        print("Conexão encerrada.")