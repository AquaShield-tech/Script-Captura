from datetime import datetime, timedelta
import os
import platform
import socket
import sys
import time
import uuid

import mysql.connector
import psutil
import requests

INTERVALO_CAPTURA = int(os.getenv("INTERVALO_CAPTURA", "5"))
INTERVALO_ALERTA = int(os.getenv("INTERVALO_ALERTA", "300"))

LIMITE_CPU_ATENCAO = 50.0
LIMITE_CPU_CRITICO = 80.0

LIMITE_MEMORIA_ATENCAO = 60.0
LIMITE_MEMORIA_CRITICO = 80.0

LIMITE_ARMAZENAMENTO_ATENCAO = 80.0
LIMITE_ARMAZENAMENTO_CRITICO = 90.0

LIMITE_LATENCIA_DISCO_ATENCAO = 25.0
LIMITE_LATENCIA_DISCO_CRITICO = 50.0

SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "adicione_a_WEBHOOK")

ultimoAlerta = {}
macFormatado = None


def conectarBanco():
    return mysql.connector.connect(
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", "sua_senha"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=os.getenv("DB_NAME", "aquashield"),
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


def obterJanelaAtual(segundos=INTERVALO_CAPTURA):
    agora = datetime.now().replace(microsecond=0)
    segundo_alinhado = (agora.second // segundos) * segundos
    return agora.replace(second=segundo_alinhado) - timedelta(seconds=0)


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
                if len(mac) == 17 and mac not in (
                    "00:00:00:00:00:00",
                    "FF:FF:FF:FF:FF:FF",
                ):
                    if estaAtiva and not mac.startswith("0A:00:27"):
                        if mac not in macsAtivos:
                            macsAtivos.append(mac)
                    else:
                        if mac not in macsSecundarios:
                            macsSecundarios.append(mac)

    listaFinal = macsAtivos + macsSecundarios
    if not listaFinal:
        macNumero = uuid.getnode()
        macFallback = ":".join(
            ["{:02X}".format((macNumero >> (i * 8)) & 0xFF) for i in range(5, -1, -1)]
        )
        listaFinal.append(macFallback)

    return listaFinal


macFormatado = obterListaMacs()[0]


def verificarMaquina():
    global macFormatado
    listaAtual = obterListaMacs()

    for macItem in listaAtual:
        macLimpo = macItem.replace(":", "").replace("-", "").strip().upper()
        cursor.execute(
            """
            SELECT id, mac_address FROM maquina
            WHERE REPLACE(REPLACE(UPPER(mac_address), ':', ''), '-', '') = %s
              AND ativo = 1
            LIMIT 1
            """,
            (macLimpo,),
        )
        resultado = cursor.fetchone()
        if resultado is not None:
            macFormatado = resultado[1]
            return resultado[0]

    macPrincipal = listaAtual[0]
    macFormatado = macPrincipal
    print(
        f"Maquina ({macPrincipal}) ainda nao cadastrada. "
        "Cadastre este MAC pelo site primeiro."
    )
    return None


def obterIdMedidaPorcentagem():
    cursor.execute(
        "SELECT id FROM medida WHERE unidade_medida = %s LIMIT 1",
        ("%",),
    )
    resultado = cursor.fetchone()
    if resultado is not None:
        return resultado[0]

    cursor.execute(
        "INSERT INTO medida (unidade_medida) VALUES (%s)",
        ("%",),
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
        (80.0, 2),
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
        (nomeComponente, idMedida),
    )
    resultadoTipo = cursor.fetchone()

    if resultadoTipo is None:
        cursor.execute(
            """
            INSERT INTO tipo_componente (tipo, fk_medida)
            VALUES (%s, %s)
            """,
            (nomeComponente, idMedida),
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
        (idTipo,),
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
        (100.0, idTipo, idAlerta),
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
        (idMaquina, idComponente),
    )
    if cursor.fetchone() is not None:
        return

    cursor.execute(
        "SELECT id FROM status_maquina WHERE estado = %s LIMIT 1",
        ("Ativo",),
    )
    resultadoStatus = cursor.fetchone()

    if resultadoStatus is None:
        cursor.execute(
            "INSERT INTO status_maquina (estado) VALUES (%s)",
            ("Ativo",),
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
        (idMaquina, idComponente, idStatus),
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
        (idComponente,),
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
                (idDefCritico,),
            )
            resCritico = cursor.fetchone()
            if resCritico is not None:
                limiteCritico = float(resCritico[0])

    return idDefAtencao, limiteAtencao, idDefCritico, limiteCritico


def salvarLeitura(idMaquina, idComponente, nomeComponente, valor, data_hora=None):
    idMedida = obterIdMedidaPorcentagem()
    valorArredondado = round(float(valor), 2)
    momento = data_hora if data_hora is not None else datetime.now()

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
            momento,
            idMedida,
            idMaquina,
            idComponente,
        ),
    )

    idLeitura = cursor.lastrowid
    idDefAtencao, limiteAtencao, idDefCritico, limiteCritico = obterLimitesAtuais(
        idComponente, nomeComponente
    )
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
            (idLeitura, fkDefinicaoAlerta),
        )


def capturarCpuDetalhada():
    try:
        if hasattr(psutil, "cpu_times_percent"):
            tempos = psutil.cpu_times_percent(interval=1)
            idle = getattr(tempos, "idle", 0.0)
            uso_total = round(max(0.0, min(100.0, 100.0 - float(idle))), 2)
            iowait = getattr(tempos, "iowait", None)
            iowait_val = round(float(iowait), 2) if iowait is not None else None
            return uso_total, iowait_val
    except Exception as erro:
        print("Erro ao coletar CPU detalhada, usando fallback:", erro)

    return round(float(psutil.cpu_percent(interval=1)), 2), None


def capturarMemoriaESwap():
    ram_pct = None
    swap_pct = None

    try:
        ram_pct = round(float(psutil.virtual_memory().percent), 2)
    except Exception as erro:
        print("Erro ao consultar memoria RAM:", erro)

    try:
        swap_pct = round(float(psutil.swap_memory().percent), 2)
    except Exception as erro:
        print("Erro ao consultar memoria SWAP:", erro)

    return ram_pct, swap_pct


def capturarDadosDisco():
    disco_uso_pct = None
    espaco_livre_gb = None

    try:
        disco = psutil.disk_usage(os.path.abspath(os.sep))
        disco_uso_pct = round(float(disco.percent), 2)
        espaco_livre_gb = round(float(disco.free) / (1024 ** 3), 2)
    except OSError as erro:
        print("Nao foi possivel consultar o espaco do disco:", erro)

    try:
        io_antes = psutil.disk_io_counters()
        time.sleep(1)
        io_depois = psutil.disk_io_counters()

        if not io_antes or not io_depois:
            return disco_uso_pct, espaco_livre_gb, None, None, None

        reads = io_depois.read_count - io_antes.read_count
        writes = io_depois.write_count - io_antes.write_count
        read_time = io_depois.read_time - io_antes.read_time
        write_time = io_depois.write_time - io_antes.write_time

        latencia_leitura = round((read_time / reads), 2) if reads > 0 else 0.0
        latencia_escrita = round((write_time / writes), 2) if writes > 0 else 0.0

        if hasattr(io_depois, "busy_time"):
            busy_time = io_depois.busy_time - io_antes.busy_time
            atividade = round(min((busy_time / 1000.0) * 100.0, 100.0), 2)
        else:
            atividade = 0.0

        return disco_uso_pct, espaco_livre_gb, atividade, latencia_leitura, latencia_escrita

    except Exception as erro:
        print("Erro ao consultar I/O do disco:", erro)
        return disco_uso_pct, espaco_livre_gb, None, None, None


def salvarDiagnosticoTelemetria(
    id_maquina,
    janela_hora,
    cpu_uso_pct,
    cpu_iowait_pct,
    ram_uso_pct,
    swap_uso_pct,
    disco_uso_pct,
    disco_atividade_pct,
    disco_latencia_leitura_ms,
    disco_latencia_escrita_ms,
):
    sql = """
        INSERT INTO diagnostico_telemetria (
            fk_maquina,
            data_hora,
            cpu_uso_pct,
            cpu_iowait_pct,
            ram_uso_pct,
            swap_uso_pct,
            disco_uso_pct,
            disco_atividade_pct,
            disco_latencia_leitura_ms,
            disco_latencia_escrita_ms
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            cpu_uso_pct = COALESCE(VALUES(cpu_uso_pct), cpu_uso_pct),
            cpu_iowait_pct = COALESCE(VALUES(cpu_iowait_pct), cpu_iowait_pct),
            ram_uso_pct = COALESCE(VALUES(ram_uso_pct), ram_uso_pct),
            swap_uso_pct = COALESCE(VALUES(swap_uso_pct), swap_uso_pct),
            disco_uso_pct = COALESCE(VALUES(disco_uso_pct), disco_uso_pct),
            disco_atividade_pct = COALESCE(VALUES(disco_atividade_pct), disco_atividade_pct),
            disco_latencia_leitura_ms = COALESCE(
                VALUES(disco_latencia_leitura_ms), disco_latencia_leitura_ms
            ),
            disco_latencia_escrita_ms = COALESCE(
                VALUES(disco_latencia_escrita_ms), disco_latencia_escrita_ms
            )
    """

    valores = (
        id_maquina,
        janela_hora,
        cpu_uso_pct,
        cpu_iowait_pct,
        ram_uso_pct,
        swap_uso_pct,
        disco_uso_pct,
        disco_atividade_pct,
        disco_latencia_leitura_ms,
        disco_latencia_escrita_ms,
    )

    cursor.execute(sql, valores)


def obterIpLocal():
    try:
        hostname = socket.gethostname()
        return hostname, socket.gethostbyname(hostname)
    except Exception:
        return socket.gethostname(), "N/A"


def enviarAlertaSlack(componente, nivel, valor, limite, unidade):
    if not SLACK_WEBHOOK_URL or SLACK_WEBHOOK_URL == "adicione_a_WEBHOOK":
        print("URL do Slack nao configurada.")
        return False

    hostname, ipMaquina = obterIpLocal()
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
            timeout=5,
        )
        resposta.raise_for_status()
        print("Alerta enviado para o Slack!")
    except requests.exceptions.RequestException as erro:
        print("Erro ao enviar alerta para o Slack:", erro)
        return False

    try:
        garantirConexao()
        idMaquina = verificarMaquina()
        if idMaquina is None:
            print("Nao foi possivel identificar a maquina no banco.")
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
        cursor.execute(sql, (idMaquina, idComponente, nivel, valor, limite))
        banco.commit()
        print("Alerta registrado na tabela Slack!")
    except mysql.connector.Error as erro:
        banco.rollback()
        print("Erro ao registrar alerta no banco de dados:", erro)

    return True


def verificarAlertaSlack(componente, nivel, valor, limite, unidade):
    if nivel == "CRÍTICO":
        agora = time.time()
        if componente not in ultimoAlerta or (agora - ultimoAlerta[componente]) >= INTERVALO_ALERTA:
            enviado = enviarAlertaSlack(componente, nivel, valor, limite, unidade)
            if enviado:
                ultimoAlerta[componente] = agora


def gerarAlertas(
    usoCPU,
    usoMemoria,
    armazenamentoDisco,
    espacoLivreGB,
    latenciaLeitura,
    latenciaEscrita,
):
    alertasEncontrados = False
    print("\n========== ALERTAS AQUASHIELD ==========")

    if usoCPU is not None:
        if usoCPU > LIMITE_CPU_CRITICO:
            print("\nALERTA CRITICO: utilizacao da CPU acima de 80%.")
            print("Uso atual:", round(usoCPU, 2), "%")
            alertasEncontrados = True
            verificarAlertaSlack("CPU", "CRÍTICO", round(usoCPU, 2), LIMITE_CPU_CRITICO, "%")
        elif usoCPU >= LIMITE_CPU_ATENCAO:
            print("\nATENCAO: utilizacao da CPU acima de 50%.")
            print("Uso atual:", round(usoCPU, 2), "%")
            alertasEncontrados = True

    if usoMemoria is not None:
        if usoMemoria > LIMITE_MEMORIA_CRITICO:
            print("\nALERTA CRITICO: utilizacao da RAM acima de 80%.")
            print("Uso atual:", round(usoMemoria, 2), "%")
            alertasEncontrados = True
            verificarAlertaSlack("RAM", "CRÍTICO", round(usoMemoria, 2), LIMITE_MEMORIA_CRITICO, "%")
        elif usoMemoria >= LIMITE_MEMORIA_ATENCAO:
            print("\nATENCAO: utilizacao da RAM acima de 60%.")
            print("Uso atual:", round(usoMemoria, 2), "%")
            alertasEncontrados = True

    if armazenamentoDisco is not None:
        if armazenamentoDisco >= LIMITE_ARMAZENAMENTO_CRITICO:
            print("\nALERTA CRITICO: disco com 90% ou mais de ocupacao.")
            print("Ocupacao atual:", round(armazenamentoDisco, 2), "%")
            alertasEncontrados = True
            verificarAlertaSlack(
                "Disco", "CRÍTICO", round(armazenamentoDisco, 2), LIMITE_ARMAZENAMENTO_CRITICO, "%"
            )
        elif armazenamentoDisco >= LIMITE_ARMAZENAMENTO_ATENCAO:
            print("\nATENCAO: disco com 80% ou mais de ocupacao.")
            print("Ocupacao atual:", round(armazenamentoDisco, 2), "%")
            alertasEncontrados = True

        if espacoLivreGB is not None:
            print("Espaco livre:", round(espacoLivreGB, 2), "GB")

    if latenciaLeitura is not None:
        if latenciaLeitura > LIMITE_LATENCIA_DISCO_CRITICO:
            print("\nALERTA CRITICO: latencia de leitura acima de 50 ms.")
            print("Latencia atual:", round(latenciaLeitura, 2), "ms")
            alertasEncontrados = True
            verificarAlertaSlack(
                "Latência de leitura do disco",
                "CRÍTICO",
                round(latenciaLeitura, 2),
                LIMITE_LATENCIA_DISCO_CRITICO,
                " ms",
            )
        elif latenciaLeitura > LIMITE_LATENCIA_DISCO_ATENCAO:
            print("\nATENCAO: latencia de leitura acima de 25 ms.")
            print("Latencia atual:", round(latenciaLeitura, 2), "ms")
            alertasEncontrados = True

    if latenciaEscrita is not None:
        if latenciaEscrita > LIMITE_LATENCIA_DISCO_CRITICO:
            print("\nALERTA CRITICO: latencia de escrita acima de 50 ms.")
            print("Latencia atual:", round(latenciaEscrita, 2), "ms")
            alertasEncontrados = True
            verificarAlertaSlack(
                "Latência de escrita do disco",
                "CRÍTICO",
                round(latenciaEscrita, 2),
                LIMITE_LATENCIA_DISCO_CRITICO,
                " ms",
            )
        elif latenciaEscrita > LIMITE_LATENCIA_DISCO_ATENCAO:
            print("\nATENCAO: latencia de escrita acima de 25 ms.")
            print("Latencia atual:", round(latenciaEscrita, 2), "ms")
            alertasEncontrados = True

    if not alertasEncontrados:
        print("Nenhum alerta foi identificado nesta captura.")


def executarCicloCompleto():
    garantirConexao()
    idMaquina = verificarMaquina()
    if idMaquina is None:
        return

    janela_hora = obterJanelaAtual()
    cpu_uso_pct, cpu_iowait_pct = capturarCpuDetalhada()
    ram_uso_pct, swap_uso_pct = capturarMemoriaESwap()
    (
        disco_uso_pct,
        espaco_livre_gb,
        disco_atividade_pct,
        disco_latencia_leitura_ms,
        disco_latencia_escrita_ms,
    ) = capturarDadosDisco()

    hostname, _ = obterIpLocal()
    print("\n================================")
    print("       CAPTURA AQUASHIELD")
    print("================================")
    print("Maquina:", hostname)
    print("MAC:", macFormatado)
    print("CPU:", cpu_uso_pct, "% | iowait:", cpu_iowait_pct)
    print("RAM:", ram_uso_pct, "% | SWAP:", swap_uso_pct)
    print(
        f"Disco: {disco_uso_pct}% | Ativ: {disco_atividade_pct}% | "
        f"R: {disco_latencia_leitura_ms}ms | W: {disco_latencia_escrita_ms}ms"
    )
    if espaco_livre_gb is not None:
        print("Espaco livre no disco:", espaco_livre_gb, "GB")

    try:
        salvarDiagnosticoTelemetria(
            id_maquina=idMaquina,
            janela_hora=janela_hora,
            cpu_uso_pct=cpu_uso_pct,
            cpu_iowait_pct=cpu_iowait_pct,
            ram_uso_pct=ram_uso_pct,
            swap_uso_pct=swap_uso_pct,
            disco_uso_pct=disco_uso_pct,
            disco_atividade_pct=disco_atividade_pct,
            disco_latencia_leitura_ms=disco_latencia_leitura_ms,
            disco_latencia_escrita_ms=disco_latencia_escrita_ms,
        )

        capturas = [
            ("CPU", cpu_uso_pct),
            ("RAM", ram_uso_pct),
            ("Disco", disco_uso_pct),
        ]

        for nomeComponente, percentual in capturas:
            if percentual is None:
                print(nomeComponente + ": nao capturado.")
                continue

            idComponente = obterIdComponente(nomeComponente)
            salvarLeitura(
                idMaquina=idMaquina,
                idComponente=idComponente,
                nomeComponente=nomeComponente,
                valor=percentual,
                data_hora=janela_hora,
            )

        banco.commit()
        print("\n[OK] Telemetria e leituras salvas no banco aquashield.")

        gerarAlertas(
            usoCPU=cpu_uso_pct,
            usoMemoria=ram_uso_pct,
            armazenamentoDisco=disco_uso_pct,
            espacoLivreGB=espaco_livre_gb,
            latenciaLeitura=disco_latencia_leitura_ms,
            latenciaEscrita=disco_latencia_escrita_ms,
        )

    except mysql.connector.Error as erro:
        banco.rollback()
        print("Erro ao salvar dados no banco:", erro)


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
        (idMaquina,),
    )

    registros = cursor.fetchall()
    print("\nDados Capturados")

    if not registros:
        print("Nenhum dado capturado para esta maquina.")
        return

    print("Componente | Data/Hora | Valor")
    print("--------------------------------------")
    for linha in registros:
        print(linha[0], "|", linha[1], "|", str(linha[2]) + " " + linha[3])


def capturaAutomatica():
    print("\n===== CAPTURA AUTOMATICA AQUASHIELD =====")
    print(f"Nova captura a cada {INTERVALO_CAPTURA} segundos.")
    print("Pressione Ctrl+C para parar.")

    try:
        while True:
            inicio = time.time()
            executarCicloCompleto()
            restante = INTERVALO_CAPTURA - (time.time() - inicio)
            if restante > 0:
                time.sleep(restante)
    except KeyboardInterrupt:
        print("\nCaptura automatica encerrada.")


if __name__ == "__main__":
    try:
        if "--auto" in sys.argv or os.getenv("MODO_AUTOMATICO", "").lower() == "true":
            capturaAutomatica()
        else:
            while True:
                print("\n==============================")
                print("          AQUASHIELD")
                print("==============================")
                print("MAC:", macFormatado)
                print("\n1 - Capturar dados (1 ciclo)")
                print("2 - Captura automatica")
                print("3 - Ver dados")
                print("4 - Sair")

                opcao = input("Escolha uma opcao: ").strip()

                if opcao == "1":
                    executarCicloCompleto()
                elif opcao == "2":
                    capturaAutomatica()
                elif opcao == "3":
                    visualizarDados()
                elif opcao == "4":
                    print("Encerrando programa...")
                    break
                else:
                    print("Opcao invalida.")

    except KeyboardInterrupt:
        print("\nPrograma interrompido.")

    finally:
        try:
            cursor.close()
            banco.close()
        except mysql.connector.Error:
            pass