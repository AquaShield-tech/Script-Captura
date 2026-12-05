import json  # Serializa a lista de utilização por núcleo para o campo JSON do MySQL
import os  # Leitura de variáveis de ambiente
import platform  # Identifica o sistema operacional (Windows ou Linux/EC2)
import socket  # Obtém o hostname e IP da máquina
import sys  # Leitura de argumentos de execução (--auto)
import time  # Controle do intervalo entre capturas e cooldown de alertas
import uuid  # Fallback para leitura do MAC address
from datetime import datetime  # Data e hora exata da coleta

import mysql.connector  # Driver de conexão com o MySQL
import psutil  # Coleta de métricas de hardware em tempo real
import requests  # Envio de alertas via Webhook para o Slack

# ==============================================================================
# 1. CONFIGURAÇÕES E CONEXÃO COM O BANCO DE DADOS
# ==============================================================================
INTERVALO_CAPTURA = 5

# Limite de saturação para telemetria detalhada de CPU
LIMITE_SATURACAO_CPU = 80.0

# Limites padrão para monitoramento geral (CPU, RAM, Disco e Latência)
LIMITE_CPU_ATENCAO = 50.0
LIMITE_CPU_CRITICO = 80.0

LIMITE_MEMORIA_ATENCAO = 60.0
LIMITE_MEMORIA_CRITICO = 80.0

LIMITE_ARMAZENAMENTO_ATENCAO = 80.0
LIMITE_ARMAZENAMENTO_CRITICO = 90.0

LIMITE_LATENCIA_DISCO_ATENCAO = 25.0
LIMITE_LATENCIA_DISCO_CRITICO = 50.0

# Configurações do Slack (Webhook e cooldown de 5 minutos)
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "adicione_a_WEBHOOK")
INTERVALO_ALERTA = 300
ultimoAlerta = {}


def conectarBanco():
    return mysql.connector.connect(
        user=os.getenv("DB_USER", "ubuntu"),
        password=os.getenv("DB_PASSWORD", "urubu100"),
        host=os.getenv("DB_HOST", "mysql-demo"),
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
    print(f"Máquina ({macPrincipal}) ainda não cadastrada no AquaShield. Cadastre este MAC pelo site primeiro.")
    return None


# ==============================================================================
# 3. AUXILIARES DE CADASTRO E CONFIGURAÇÃO NO BANCO (MONITORAMENTO GERAL)
# ==============================================================================
def obterIdMedidaPorcentagem():
    cursor.execute(
        "SELECT id FROM medida WHERE unidade_medida = %s LIMIT 1",
        ("%",)
    )
    resultado = cursor.fetchone()
    if resultado is not None:
        return resultado[0]

    cursor.execute(
        "INSERT INTO medida (unidade_medida) VALUES (%s)",
        ("%",)
    )
    banco.commit()
    return cursor.lastrowid


def obterIdAlerta():
    cursor.execute("SELECT id FROM definicao_alerta LIMIT 1")
    resultado = cursor.fetchone()
    if resultado is not None:
        return resultado[0]

    cursor.execute(
        "INSERT INTO definicao_alerta (valor_limite, fk_alerta_descricao) VALUES (%s, %s)",
        (80.0, 2)
    )
    banco.commit()
    return cursor.lastrowid


def obterIdComponente(nomeComponente):
    idMedida = obterIdMedidaPorcentagem()

    cursor.execute(
        """
        SELECT id FROM tipo_componente
        WHERE tipo = %s AND fk_medida = %s
        LIMIT 1
        """,
        (nomeComponente, idMedida)
    )
    resultadoTipo = cursor.fetchone()

    if resultadoTipo is None:
        cursor.execute(
            """
            INSERT INTO tipo_componente (tipo, fk_medida)
            VALUES (%s, %s)
            """,
            (nomeComponente, idMedida)
        )
        banco.commit()
        idTipo = cursor.lastrowid
    else:
        idTipo = resultadoTipo[0]

    cursor.execute(
        """
        SELECT id FROM componente
        WHERE fk_tipoComponente = %s
        LIMIT 1
        """,
        (idTipo,)
    )
    resultadoComponente = cursor.fetchone()

    if resultadoComponente is not None:
        return resultadoComponente[0]

    idAlerta = obterIdAlerta()

    cursor.execute(
        """
        INSERT INTO componente
        (valor_maximo, fk_tipoComponente, fk_definicaoAlerta)
        VALUES (%s, %s, %s)
        """,
        (100.0, idTipo, idAlerta)
    )
    banco.commit()
    return cursor.lastrowid


def garantirConfiguracao(idMaquina, idComponente):
    cursor.execute(
        """
        SELECT fk_statusMaquina FROM configuracao
        WHERE fk_maquina = %s AND fk_componente = %s
        LIMIT 1
        """,
        (idMaquina, idComponente)
    )
    if cursor.fetchone() is not None:
        return

    cursor.execute(
        "SELECT id FROM status_maquina WHERE estado = %s LIMIT 1",
        ("Ativo",)
    )
    resultadoStatus = cursor.fetchone()

    if resultadoStatus is None:
        cursor.execute(
            "INSERT INTO status_maquina (estado) VALUES (%s)",
            ("Ativo",)
        )
        banco.commit()
        idStatus = cursor.lastrowid
    else:
        idStatus = resultadoStatus[0]

    cursor.execute(
        """
        INSERT INTO configuracao
        (fk_maquina, fk_componente, fk_statusMaquina)
        VALUES (%s, %s, %s)
        """,
        (idMaquina, idComponente, idStatus)
    )
    banco.commit()


def obterLimitesAtuais(idComponente, nomeComponente):
    limiteAtencao = LIMITE_CPU_ATENCAO
    limiteCritico = LIMITE_CPU_CRITICO
    idDefAtencao = 1
    idDefCritico = 5

    if nomeComponente == "RAM":
        limiteAtencao = LIMITE_MEMORIA_ATENCAO
        limiteCritico = LIMITE_MEMORIA_CRITICO
        idDefAtencao = 2
        idDefCritico = 5
    elif nomeComponente == "Disco":
        limiteAtencao = LIMITE_ARMAZENAMENTO_ATENCAO
        limiteCritico = LIMITE_ARMAZENAMENTO_CRITICO
        idDefAtencao = 3
        idDefCritico = 6

    cursor.execute(
        """
        SELECT
            da.id,
            da.valor_limite,
            da_crit.id,
            da_crit.valor_limite
        FROM componente c
        INNER JOIN definicao_alerta da ON c.fk_definicaoAlerta = da.id
        LEFT JOIN definicao_alerta da_crit ON c.fk_definicaoAlertaCritico = da_crit.id
        WHERE c.id = %s
        LIMIT 1
        """,
        (idComponente,)
    )
    res = cursor.fetchone()
    if res is not None:
        idDefAtencao = res[0]
        limiteAtencao = float(res[1])
        if res[2] is not None and res[3] is not None:
            idDefCritico = res[2]
            limiteCritico = float(res[3])
        else:
            cursor.execute(
                "SELECT valor_limite FROM definicao_alerta WHERE id = %s LIMIT 1",
                (idDefCritico,)
            )
            resCritico = cursor.fetchone()
            if resCritico is not None:
                limiteCritico = float(resCritico[0])

    return idDefAtencao, limiteAtencao, idDefCritico, limiteCritico


# ==============================================================================
# 4. COLETA DETALHADA DE CPU (MÓDULO INDIVIDUAL - leitura_cpu_detalhada)
# ==============================================================================
def contarProcessosAtivos():
    sistema = platform.system().lower()

    if sistema == "windows":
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


# ==============================================================================
# 5. COLETA GERAL DE HARDWARE, ALERTAS E SLACK (leitura / leitura_alerta / slack)
# ==============================================================================
def salvarLeitura(idMaquina, idComponente, nomeComponente, valor):
    idMedida = obterIdMedidaPorcentagem()
    valorArredondado = round(float(valor), 2)

    garantirConfiguracao(idMaquina, idComponente)

    cursor.execute(
        """
        INSERT INTO leitura
        (valor, data_hora, fk_medida,
        configuracao_fk_maquina, configuracao_fk_componente)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (
            valorArredondado,
            datetime.now(),
            idMedida,
            idMaquina,
            idComponente
        )
    )

    idLeitura = cursor.lastrowid
    idDefAtencao, limiteAtencao, idDefCritico, limiteCritico = obterLimitesAtuais(idComponente, nomeComponente)
    fkDefinicaoAlerta = None

    if nomeComponente in ("CPU", "RAM"):
        if valorArredondado > limiteCritico:
            fkDefinicaoAlerta = idDefCritico
        elif valorArredondado >= limiteAtencao:
            fkDefinicaoAlerta = idDefAtencao
    elif nomeComponente == "Disco":
        if valorArredondado >= limiteCritico:
            fkDefinicaoAlerta = idDefCritico
        elif valorArredondado >= limiteAtencao:
            fkDefinicaoAlerta = idDefAtencao

    if fkDefinicaoAlerta is not None:
        cursor.execute(
            "INSERT INTO leitura_alerta (fk_leitura, fk_definicaoAlerta) VALUES (%s, %s)",
            (idLeitura, fkDefinicaoAlerta)
        )


def capturarDadosDisco():
    try:
        io_antes = psutil.disk_io_counters()
        time.sleep(1)
        io_depois = psutil.disk_io_counters()

        if not io_antes or not io_depois:
            return None, None, None

        reads = io_depois.read_count - io_antes.read_count
        writes = io_depois.write_count - io_antes.write_count
        read_time = io_depois.read_time - io_antes.read_time
        write_time = io_depois.write_time - io_antes.write_time

        latenciaLeitura = (read_time / reads) if reads > 0 else 0.0
        latenciaEscrita = (write_time / writes) if writes > 0 else 0.0

        if hasattr(io_depois, "busy_time"):
            busy_time = io_depois.busy_time - io_antes.busy_time
            atividade = min((busy_time / 1000.0) * 100.0, 100.0)
        else:
            atividade = 0.0

        return atividade, latenciaLeitura, latenciaEscrita

    except Exception as erro:
        print("Erro ao consultar os dados do disco:", erro)
        return None, None, None


def enviarAlertaSlack(componente, nivel, valor, limite, unidade):
    if not SLACK_WEBHOOK_URL or SLACK_WEBHOOK_URL == "adicione_a_WEBHOOK":
        print("URL do Slack não configurada.")
        return False

    hostname = socket.gethostname()
    try:
        ipMaquina = socket.gethostbyname(hostname)
    except socket.gaierror:
        ipMaquina = "127.0.0.1"
    so = platform.system()
    versaoSO = platform.release()
    dataHora = datetime.now().strftime("%d/%m/%Y às %H:%M")

    mensagem = (
        f":warning: *ALERTA AQUASHIELD*\n\n"
        f"*IDENTIFICAÇÃO DA MÁQUINA*\n"
        f"*Hostname:* {hostname}\n"
        f"*Endereço IP:* {ipMaquina}\n"
        f"*Sistema operacional:* {so}\n"
        f"*Versão:* {versaoSO}\n\n"
        f"*INFORMAÇÕES DO ALERTA*\n"
        f"*Componente:* {componente}\n"
        f"*Nível:* {nivel}\n"
        f"*Valor identificado:* {valor}{unidade}\n"
        f"*Limite configurado:* {limite}{unidade}\n"
        f"*Data e horário:* {dataHora}\n\n"
        f"*AÇÃO RECOMENDADA*\n"
        f"Verificar o consumo do componente e identificar "
        f"possíveis sobrecargas no servidor SCADA."
    )

    try:
        resposta = requests.post(
            SLACK_WEBHOOK_URL,
            json={"text": mensagem},
            timeout=5
        )
        resposta.raise_for_status()
        print("Alerta enviado para o Slack!")
    except requests.exceptions.RequestException as erro:
        print("Erro ao enviar alerta para o Slack:", erro)
        return False

    # Registra os dados do alerta na tabela slack
    try:
        garantirConexao()
        idMaquina = verificarMaquina()

        if idMaquina is None:
            print("Não foi possível identificar a máquina no banco.")
            return True

        nomeComponenteBanco = "Disco" if componente.startswith("Latência") else componente
        idComponente = obterIdComponente(nomeComponenteBanco)
        garantirConfiguracao(idMaquina, idComponente)

        sql = """
            INSERT INTO slack (
                fk_maquina,
                fk_componente,
                nivelAlerta,
                valorIdentificado,
                limiteConfigurado
            )
            VALUES (%s, %s, %s, %s, %s)
        """
        valores = (idMaquina, idComponente, nivel, valor, limite)

        cursor.execute(sql, valores)
        banco.commit()

        print(f"Alerta registrado na tabela Slack! (Máquina ID: {idMaquina} | Componente ID: {idComponente})")

    except mysql.connector.Error as erro:
        banco.rollback()
        print("Erro ao registrar alerta no banco de dados:", erro)

    return True


def verificarAlertaSlack(componente, nivel, valor, limite, unidade):
    if nivel == "CRÍTICO":
        agora = time.time()
        if componente not in ultimoAlerta or agora - ultimoAlerta[componente] >= INTERVALO_ALERTA:
            enviado = enviarAlertaSlack(componente, nivel, valor, limite, unidade)
            if enviado:
                ultimoAlerta[componente] = agora


def gerarAlertas(
    usoCPU,
    usoMemoria,
    armazenamentoDisco,
    espacoLivreGB,
    latenciaLeitura,
    latenciaEscrita
):
    alertasEncontrados = False
    print("\n========== ALERTAS AQUASHIELD ==========")

    # Alertas da CPU
    if usoCPU is not None:
        if usoCPU > LIMITE_CPU_CRITICO:
            print(f"\nALERTA CRÍTICO: utilização da CPU acima de 80% ({round(usoCPU, 2)}%).")
            alertasEncontrados = True
            verificarAlertaSlack("CPU", "CRÍTICO", round(usoCPU, 2), LIMITE_CPU_CRITICO, "%")
        elif usoCPU >= LIMITE_CPU_ATENCAO:
            print(f"\nATENÇÃO: utilização da CPU acima de 50% ({round(usoCPU, 2)}%).")
            alertasEncontrados = True

    # Alertas da memória RAM
    if usoMemoria is not None:
        if usoMemoria > LIMITE_MEMORIA_CRITICO:
            print(f"\nALERTA CRÍTICO: utilização da RAM acima de 80% ({round(usoMemoria, 2)}%).")
            alertasEncontrados = True
            verificarAlertaSlack("RAM", "CRÍTICO", round(usoMemoria, 2), LIMITE_MEMORIA_CRITICO, "%")
        elif usoMemoria >= LIMITE_MEMORIA_ATENCAO:
            print(f"\nATENÇÃO: utilização da RAM acima de 60% ({round(usoMemoria, 2)}%).")
            alertasEncontrados = True

    # Alertas de armazenamento
    if armazenamentoDisco is not None:
        if armazenamentoDisco >= LIMITE_ARMAZENAMENTO_CRITICO:
            print(f"\nALERTA CRÍTICO: disco com 90% ou mais de ocupação ({round(armazenamentoDisco, 2)}%).")
            alertasEncontrados = True
            verificarAlertaSlack("Disco", "CRÍTICO", round(armazenamentoDisco, 2), LIMITE_ARMAZENAMENTO_CRITICO, "%")
        elif armazenamentoDisco >= LIMITE_ARMAZENAMENTO_ATENCAO:
            print(f"\nATENÇÃO: disco com 80% ou mais de ocupação ({round(armazenamentoDisco, 2)}%).")
            alertasEncontrados = True

        if espacoLivreGB is not None:
            print(f"Espaço livre: {round(espacoLivreGB, 2)} GB")

    # Alertas de latência de leitura
    if latenciaLeitura is not None:
        if latenciaLeitura > LIMITE_LATENCIA_DISCO_CRITICO:
            print(f"\nALERTA CRÍTICO: latência de leitura acima de 50 ms ({round(latenciaLeitura, 2)} ms).")
            alertasEncontrados = True
            verificarAlertaSlack("Latência de leitura do disco", "CRÍTICO", round(latenciaLeitura, 2), LIMITE_LATENCIA_DISCO_CRITICO, " ms")
        elif latenciaLeitura > LIMITE_LATENCIA_DISCO_ATENCAO:
            print(f"\nATENÇÃO: latência de leitura acima de 25 ms ({round(latenciaLeitura, 2)} ms).")
            alertasEncontrados = True

    # Alertas de latência de escrita
    if latenciaEscrita is not None:
        if latenciaEscrita > LIMITE_LATENCIA_DISCO_CRITICO:
            print(f"\nALERTA CRÍTICO: latência de escrita acima de 50 ms ({round(latenciaEscrita, 2)} ms).")
            alertasEncontrados = True
            verificarAlertaSlack("Latência de escrita do disco", "CRÍTICO", round(latenciaEscrita, 2), LIMITE_LATENCIA_DISCO_CRITICO, " ms")
        elif latenciaEscrita > LIMITE_LATENCIA_DISCO_ATENCAO:
            print(f"\nATENÇÃO: latência de escrita acima de 25 ms ({round(latenciaEscrita, 2)} ms).")
            alertasEncontrados = True

    if not alertasEncontrados:
        print("Nenhum alerta foi identificado nesta captura.")


# ==============================================================================
# 6. EXECUÇÃO UNIFICADA DE CAPTURA E VISUALIZAÇÃO
# ==============================================================================
def capturarDadosUnificados():
    garantirConexao()
    idMaquina = verificarMaquina()

    if idMaquina is None:
        return

    # --- ETAPA A: TELEMETRIA DETALHADA DE CPU ---
    dadosCPU = capturarDadosDetalhadosCPU()

    try:
        dataHoraRegistro = salvarLeituraCPU(idMaquina, dadosCPU)

        lista_nucleos = json.loads(dadosCPU["utilizacao_por_nucleo"])
        nucleos_formatados = " | ".join(
            [f"N{i + 1}: {val:.0f}%" for i, val in enumerate(lista_nucleos)]
        )

        status_geral = "CRÍTICO (>= 80%)" if dadosCPU["evento_saturacao"] == 1 else "ESTÁVEL"
        status_fila = "ACIMA DA CAPACIDADE" if dadosCPU["load_average_1m"] > dadosCPU["nucleos_logicos"] else "OK"

        print("\n┌──────────────────────────────────────────────────────────────────┐")
        print(f"│  AQUASHIELD • TELEMETRIA DE CPU        {dataHoraRegistro.strftime('%d/%m/%Y %H:%M:%S')}       │")
        print("├──────────────────────────────────────────────────────────────────┤")
        print(f"│  Servidor      : {socket.gethostname()} (ID #{idMaquina})")
        print(f"│  MAC Address   : {macFormatado} ({platform.system()})")
        print(f"│  Status Geral  : {status_geral}")
        print("├──────────────────────────────────────────────────────────────────┤")
        print(f"│  Uso Total     : {dadosCPU['utilizacao_total']:>6.2f}%   (Ocioso: {dadosCPU['capacidade_ociosa']:.2f}%)")
        print(f"│  Decomposição  : App {dadosCPU['tempo_user']:.1f}% | Sys {dadosCPU['tempo_system']:.1f}% | I/O Wait {dadosCPU['tempo_iowait']:.1f}%")
        print(f"│  Processos     : {dadosCPU['load_average_1m']} ativos / {dadosCPU['nucleos_logicos']} vCPUs ({status_fila})")
        print(f"│  Frequência    : {dadosCPU['frequencia_atual']:.0f} MHz  (Min: {dadosCPU['frequencia_minima']:.0f} | Max: {dadosCPU['frequencia_maxima']:.0f} MHz)")
        print("├──────────────────────────────────────────────────────────────────┤")
        print(f"│  Núcleos ({dadosCPU['nucleos_fisicos']}F/{dadosCPU['nucleos_logicos']}L): {nucleos_formatados}")
        print("└──────────────────────────────────────────────────────────────────┘")
        print("  ✔ Leitura persistida no MySQL (leitura_cpu_detalhada).")

    except mysql.connector.Error as erro:
        banco.rollback()
        print(f"  ✖ Erro ao inserir em leitura_cpu_detalhada: {erro}")

    # --- ETAPA B: TELEMETRIA GERAL (CPU, RAM, DISCO, LATÊNCIA E ALERTAS) ---
    usoCPU = dadosCPU["utilizacao_total"]
    usoMemoria = psutil.virtual_memory().percent

    try:
        disco = psutil.disk_usage(os.path.abspath(os.sep))
        armazenamentoDisco = disco.percent
        espacoLivreGB = disco.free / (1024 ** 3)
    except OSError as erro:
        print("Não foi possível consultar o espaço do disco:", erro)
        armazenamentoDisco = None
        espacoLivreGB = None

    atividadeDisco, latenciaLeitura, latenciaEscrita = capturarDadosDisco()

    print("\n--- Resumo Geral dos Componentes ---")
    print(f"Uso da CPU: {round(usoCPU, 2)}%")
    print(f"Uso da memória RAM: {round(usoMemoria, 2)}%")

    if armazenamentoDisco is not None:
        print(f"Armazenamento ocupado (Uso do Disco): {round(armazenamentoDisco, 2)}%")
    if atividadeDisco is not None:
        print(f"Atividade do disco: {round(atividadeDisco, 2)}%")
    if latenciaLeitura is not None:
        print(f"Latência de leitura: {round(latenciaLeitura, 2)} ms")
    if latenciaEscrita is not None:
        print(f"Latência de escrita: {round(latenciaEscrita, 2)} ms")

    capturas = [
        ("CPU", usoCPU),
        ("RAM", usoMemoria),
        ("Disco", armazenamentoDisco)
    ]

    try:
        for nomeComponente, percentual in capturas:
            if percentual is None:
                print(f"{nomeComponente}: não capturado.")
                continue

            idComponente = obterIdComponente(nomeComponente)
            salvarLeitura(idMaquina, idComponente, nomeComponente, percentual)

        banco.commit()

        gerarAlertas(
            usoCPU,
            usoMemoria,
            armazenamentoDisco,
            espacoLivreGB,
            latenciaLeitura,
            latenciaEscrita
        )

        print("\n[OK] Capturas gerais salvas no banco de dados aquashield.")

    except mysql.connector.Error as erro:
        banco.rollback()
        print("Erro ao salvar a captura geral:", erro)


def visualizarDados():
    garantirConexao()
    idMaquina = verificarMaquina()

    if idMaquina is None:
        return

    cursor.execute(
        """
        SELECT tc.tipo, l.data_hora, l.valor, m.unidade_medida
        FROM leitura l
        INNER JOIN configuracao cfg
            ON l.configuracao_fk_maquina = cfg.fk_maquina
            AND l.configuracao_fk_componente = cfg.fk_componente
        INNER JOIN componente c
            ON cfg.fk_componente = c.id
        INNER JOIN tipo_componente tc
            ON c.fk_tipoComponente = tc.id
        INNER JOIN medida m
            ON l.fk_medida = m.id
        WHERE cfg.fk_maquina = %s
        ORDER BY l.data_hora DESC
        LIMIT 50
        """,
        (idMaquina,)
    )
    registros = cursor.fetchall()

    print("\n--- Últimas 50 Leituras Gerais ---")
    if not registros:
        print("Nenhum dado capturado para esta máquina.")
    else:
        print("Componente | Data/Hora | Valor")
        print("--------------------------------------")
        for linha in registros:
            print(f"{linha[0]} | {linha[1]} | {linha[2]} {linha[3]}")

    cursor.execute(
        """
        SELECT
            data_hora,
            utilizacao_total,
            tempo_user,
            tempo_system,
            tempo_iowait,
            load_average_1m,
            frequencia_atual,
            evento_saturacao
        FROM leitura_cpu_detalhada
        WHERE fk_maquina = %s
        ORDER BY data_hora DESC
        LIMIT 10
        """,
        (idMaquina,)
    )
    registrosCPU = cursor.fetchall()

    print("\n--- Últimas 10 Leituras Detalhadas de CPU ---")
    if not registrosCPU:
        print("Nenhuma leitura detalhada de CPU encontrada.")
    else:
        for r in registrosCPU:
            print(
                f"{r[0]} | Total: {r[1]}% (App: {r[2]}%, Sys: {r[3]}%, IOWait: {r[4]}%) | "
                f"Ativos: {r[5]} | Freq: {r[6]} MHz | Saturação: {r[7]}"
            )


def capturaAutomatica():
    print("\n===== CAPTURA AUTOMÁTICA UNIFICADA (5s) =====")
    print("Pressione Ctrl+C para encerrar.")
    try:
        while True:
            capturarDadosUnificados()
            time.sleep(INTERVALO_CAPTURA)
    except KeyboardInterrupt:
        print("\nCaptura automática encerrada.")


# ==============================================================================
# 7. INICIALIZAÇÃO (MODO AUTOMÁTICO VIA --auto OU MENU INTERATIVO)
# ==============================================================================
try:
    if "--auto" in sys.argv or os.getenv("MODO_AUTOMATICO", "").lower() == "true":
        capturaAutomatica()
    else:
        while True:
            print("\n==================================")
            print("   AQUASHIELD - MONITORAMENTO")
            print("==================================")
            print("SO:", platform.system(), "| MAC:", macFormatado)
            print("\n1 - Capturar dados agora")
            print("2 - Captura automática (5s)")
            print("3 - Ver dados capturados")
            print("4 - Sair")

            opcao = input("Escolha uma opção: ")

            if opcao == "1":
                capturarDadosUnificados()
            elif opcao == "2":
                capturaAutomatica()
            elif opcao == "3":
                visualizarDados()
            elif opcao == "4":
                print("Encerrando programa...")
                break
            else:
                print("Opção inválida.")
except KeyboardInterrupt:
    print("\nPrograma interrompido.")
finally:
    try:
        cursor.close()
        banco.close()
    except mysql.connector.Error:
        pass