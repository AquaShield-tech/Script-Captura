import json  # Serializa a lista de utilização por núcleo para o campo JSON do MySQL
import os  # Leitura de variáveis de ambiente
import platform  # Identifica o sistema operacional (Windows ou Linux/EC2)
import socket  # Obtém o hostname da máquina
import sys  # Leitura de argumentos de execução (--auto)
import time  # Controle do intervalo de 5 segundos entre capturas
import uuid  # Fallback para leitura do MAC address
from datetime import datetime  # Data e hora exata da coleta

import mysql.connector  # Driver de conexão com o MySQL
import psutil  # Coleta de métricas de hardware em tempo real

# ==============================================================================
# 1. CONFIGURAÇÕES E CONEXÃO COM O BANCO DE DADOS
# ==============================================================================
INTERVALO_CAPTURA = 5
LIMITE_SATURACAO_CPU = 80.0


def conectarBanco():
    return mysql.connector.connect(
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", "Kiarabonfim2107!"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=os.getenv("DB_NAME", "aquashield")
    )


banco = conectarBanco()
cursor = banco.cursor()


def garantirConexao():
    global banco, cursor
    try:
        banco.ping(reconnect=True, attempts=3, delay=2)
    except mysql.connector.Error:
        banco = conectarBanco()
        cursor = banco.cursor()


# ==============================================================================
# 2. IDENTIFICAÇÃO DA MÁQUINA PELO MAC ADDRESS
# ==============================================================================
def obterListaMacs():
    macsAtivos = []
    macsSecundarios = []
    stats = psutil.net_if_stats()

    for nomeInterface, enderecos in psutil.net_if_addrs().items():
        if nomeInterface.lower().startswith("lo"):
            continue

        estaAtiva = stats[nomeInterface].isup if nomeInterface in stats else False

        for endereco in enderecos:
            if endereco.family == psutil.AF_LINK:
                mac = endereco.address.replace("-", ":").strip().upper()
                if len(mac) == 17 and mac not in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
                    # Prioriza interfaces físicas ativas e ignora adaptadores virtuais (VirtualBox)
                    if estaAtiva and not mac.startswith("0A:00:27"):
                        if mac not in macsAtivos:
                            macsAtivos.append(mac)
                    else:
                        if mac not in macsSecundarios:
                            macsSecundarios.append(mac)

    listaFinal = macsAtivos + macsSecundarios
    if not listaFinal:
        macNumero = uuid.getnode()
        macFallback = ":".join(["{:02X}".format((macNumero >> (i * 8)) & 0xFF) for i in range(5, -1, -1)])
        listaFinal.append(macFallback)

    return listaFinal


listaMacs = obterListaMacs()
macFormatado = listaMacs[0]


def verificarMaquina():
    global macFormatado
    listaAtual = obterListaMacs()

    for macItem in listaAtual:
        macLimpo = macItem.replace(":", "").replace("-", "")
        cursor.execute(
            """
            SELECT id, mac_address FROM maquina
            WHERE REPLACE(REPLACE(UPPER(mac_address), ':', ''), '-', '') = %s
              AND ativo = 1
            LIMIT 1
            """,
            (macLimpo,)
        )
        resultado = cursor.fetchone()
        if resultado is not None:
            macFormatado = resultado[1]
            return resultado[0]

    macPrincipal = listaAtual[0]
    macFormatado = macPrincipal
    print(f"Máquina ({macPrincipal}) ainda não cadastrada no AquaShield.")
    return None


# ==============================================================================
# 3. COLETA MULTIPLATAFORMA DE TELEMETRIA DE CPU (WINDOWS E LINUX/EC2)
# ==============================================================================
def contarProcessosAtivos():
    sistema = platform.system().lower()

    if sistema == "windows":
        # Inicializa a linha de base de uso de CPU de cada processo antes da janela de 1s
        processos = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                if proc.info["pid"] == 0:
                    continue
                proc.cpu_percent(interval=None)
                processos.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return processos

    # No Linux, contabiliza processos efetivamente em execução ou aguardando I/O no kernel
    ativos = 0
    for proc in psutil.process_iter(["status"]):
        try:
            if proc.info["status"] in (psutil.STATUS_RUNNING, psutil.STATUS_DISK_SLEEP):
                ativos += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    return max(1, int(ativos))


def capturarDadosDetalhadosCPU():
    sistema = platform.system().lower()
    processosWindows = contarProcessosAtivos() if sistema == "windows" else None

    # 1. Utilização individual por núcleo lógico (janela de amostragem de 1s)
    usoPorNucleo = [round(float(n), 2) for n in psutil.cpu_percent(interval=1, percpu=True)]
    utilizacaoTotal = round(sum(usoPorNucleo) / len(usoPorNucleo), 2)

    # 2. Decomposição do tempo de CPU (User, System, I/O Wait e Ocioso)
    tempos = psutil.cpu_times_percent(interval=None)
    tempoUser = round(float(getattr(tempos, "user", 0.0)), 2)
    tempoSystem = round(float(getattr(tempos, "system", 0.0)), 2)
    tempoIowait = round(float(getattr(tempos, "iowait", 0.0)), 2)
    capacidadeOciosa = round(float(getattr(tempos, "idle", max(0.0, 100.0 - utilizacaoTotal))), 2)

    # 3. Contagem de processos ativos disputando CPU
    if sistema == "windows" and processosWindows is not None:
        ativos = 0
        for proc in processosWindows:
            try:
                if proc.cpu_percent(interval=None) > 0.5:
                    ativos += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        processosAtivos = max(1, int(ativos))
    else:
        processosAtivos = contarProcessosAtivos()

    # 4. Frequência operacional em MHz (Atual, Mínima e Máxima)
    infoFreq = psutil.cpu_freq()
    if infoFreq is not None and infoFreq.current:
        freqAtual = round(float(infoFreq.current), 2)
        freqMaxima = round(float(infoFreq.max), 2) if (infoFreq.max and infoFreq.max > 0) else freqAtual
        freqMinima = round(float(infoFreq.min), 2) if (infoFreq.min and infoFreq.min > 0) else freqAtual
    else:
        freqAtual = 0.0
        freqMinima = 0.0
        freqMaxima = 0.0

    # 5. Arquitetura de núcleos e flag de saturação (>= 80%)
    nucleosFisicos = psutil.cpu_count(logical=False) or len(usoPorNucleo)
    nucleosLogicos = psutil.cpu_count(logical=True) or len(usoPorNucleo)
    eventoSaturacao = 1 if utilizacaoTotal >= LIMITE_SATURACAO_CPU else 0

    return {
        "utilizacao_total": utilizacaoTotal,
        "capacidade_ociosa": capacidadeOciosa,
        "tempo_user": tempoUser,
        "tempo_system": tempoSystem,
        "tempo_iowait": tempoIowait,
        "load_average_1m": processosAtivos,
        "frequencia_atual": freqAtual,
        "frequencia_minima": freqMinima,
        "frequencia_maxima": freqMaxima,
        "nucleos_fisicos": nucleosFisicos,
        "nucleos_logicos": nucleosLogicos,
        "utilizacao_por_nucleo": json.dumps(usoPorNucleo),
        "evento_saturacao": eventoSaturacao
    }


# ==============================================================================
# 4. PERSISTÊNCIA NO BANCO DE DADOS E EXIBIÇÃO NO TERMINAL
# ==============================================================================
def salvarLeituraCPU(idMaquina, dados):
    agora = datetime.now()

    sql = """
        INSERT INTO leitura_cpu_detalhada (
            data_hora, fk_maquina, utilizacao_total, capacidade_ociosa,
            tempo_user, tempo_system, tempo_iowait, load_average_1m,
            frequencia_atual, frequencia_minima, frequencia_maxima,
            nucleos_fisicos, nucleos_logicos, utilizacao_por_nucleo,
            evento_saturacao
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """

    valores = (
        agora,
        idMaquina,
        dados["utilizacao_total"],
        dados["capacidade_ociosa"],
        dados["tempo_user"],
        dados["tempo_system"],
        dados["tempo_iowait"],
        dados["load_average_1m"],
        dados["frequencia_atual"],
        dados["frequencia_minima"],
        dados["frequencia_maxima"],
        dados["nucleos_fisicos"],
        dados["nucleos_logicos"],
        dados["utilizacao_por_nucleo"],
        dados["evento_saturacao"]
    )

    cursor.execute(sql, valores)
    banco.commit()
    return agora


def executarCicloCaptura():
    garantirConexao()
    idMaquina = verificarMaquina()

    if idMaquina is None:
        return

    dados = capturarDadosDetalhadosCPU()

    try:
        dataHoraRegistro = salvarLeituraCPU(idMaquina, dados)

        # Formata a carga individual dos núcleos (ex: N1: 12% | N2: 8% ...)
        lista_nucleos = json.loads(dados["utilizacao_por_nucleo"])
        nucleos_formatados = " | ".join(
            [f"N{i + 1}: {val:.0f}%" for i, val in enumerate(lista_nucleos)]
        )

        # Indicadores visuais rápidos para acompanhamento durante a apresentação
        status_geral = "CRÍTICO (>= 80%)" if dados["evento_saturacao"] == 1 else "ESTÁVEL"
        status_fila = "ACIMA DA CAPACIDADE" if dados["load_average_1m"] > dados["nucleos_logicos"] else "OK"

        print("\n┌──────────────────────────────────────────────────────────────────┐")
        print(f"│  AQUASHIELD • TELEMETRIA DE CPU        {dataHoraRegistro.strftime('%d/%m/%Y %H:%M:%S')}       │")
        print("├──────────────────────────────────────────────────────────────────┤")
        print(f"│  Servidor      : {socket.gethostname()} (ID #{idMaquina})")
        print(f"│  MAC Address   : {macFormatado} ({platform.system()})")
        print(f"│  Status Geral  : {status_geral}")
        print("├──────────────────────────────────────────────────────────────────┤")
        print(f"│  Uso Total     : {dados['utilizacao_total']:>6.2f}%   (Ocioso: {dados['capacidade_ociosa']:.2f}%)")
        print(f"│  Decomposição  : App {dados['tempo_user']:.1f}% | Sys {dados['tempo_system']:.1f}% | I/O Wait {dados['tempo_iowait']:.1f}%")
        print(f"│  Processos     : {dados['load_average_1m']} ativos / {dados['nucleos_logicos']} vCPUs ({status_fila})")
        print(f"│  Frequência    : {dados['frequencia_atual']:.0f} MHz  (Min: {dados['frequencia_minima']:.0f} | Max: {dados['frequencia_maxima']:.0f} MHz)")
        print("├──────────────────────────────────────────────────────────────────┤")
        print(f"│  Núcleos ({dados['nucleos_fisicos']}F/{dados['nucleos_logicos']}L): {nucleos_formatados}")
        print("└──────────────────────────────────────────────────────────────────┘")
        print("  ✔ Leitura persistida no MySQL (leitura_cpu_detalhada).")

    except mysql.connector.Error as erro:
        banco.rollback()
        print(f"  ✖ Erro ao inserir no MySQL: {erro}")


def capturaAutomatica():
    print("\n===== CAPTURA AUTOMÁTICA DE CPU (5s) =====")
    print("Pressione Ctrl+C para encerrar.")
    try:
        while True:
            executarCicloCaptura()
            time.sleep(INTERVALO_CAPTURA)
    except KeyboardInterrupt:
        print("\nCaptura automática encerrada.")


# ==============================================================================
# 5. INICIALIZAÇÃO (MODO AUTOMÁTICO VIA --auto OU MENU INTERATIVO)
# ==============================================================================
try:
    if "--auto" in sys.argv or os.getenv("MODO_AUTOMATICO", "").lower() == "true":
        capturaAutomatica()
    else:
        while True:
            print("\n==================================")
            print("   AQUASHIELD - TELEMETRIA CPU")
            print("==================================")
            print("SO:", platform.system(), "| MAC:", macFormatado)
            print("\n1 - Capturar dados agora")
            print("2 - Captura automática (5s)")
            print("3 - Sair")

            opcao = input("Escolha uma opção: ")

            if opcao == "1":
                executarCicloCaptura()
            elif opcao == "2":
                capturaAutomatica()
            elif opcao == "3":
                print("Encerrando...")
                break
            else:
                print("Opção inválida.")
except KeyboardInterrupt:
    print("\nExecução interrompida.")
finally:
    try:
        cursor.close()
        banco.close()
    except mysql.connector.Error:
        pass