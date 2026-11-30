from datetime import datetime, timedelta
import os
import platform
import socket
import sys
import time
import uuid

import mysql.connector
import psutil

INTERVALO_CAPTURA = 5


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
    try:
        disco = psutil.disk_usage(os.path.abspath(os.sep))
        disco_uso_pct = round(float(disco.percent), 2)
    except OSError as erro:
        print("Nao foi possivel consultar o espaco do disco:", erro)

    try:
        io_antes = psutil.disk_io_counters()
        time.sleep(1)
        io_depois = psutil.disk_io_counters()

        if not io_antes or not io_depois:
            return disco_uso_pct, None, None, None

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

        return disco_uso_pct, atividade, latencia_leitura, latencia_escrita

    except Exception as erro:
        print("Erro ao consultar I/O do disco:", erro)
        return disco_uso_pct, None, None, None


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


def executarCicloColeta():
    garantirConexao()
    id_maquina = verificarMaquina()
    if id_maquina is None:
        return

    janela_hora = obterJanelaAtual()
    cpu_uso_pct, cpu_iowait_pct = capturarCpuDetalhada()
    ram_uso_pct, swap_uso_pct = capturarMemoriaESwap()
    (
        disco_uso_pct,
        disco_atividade_pct,
        disco_latencia_leitura_ms,
        disco_latencia_escrita_ms,
    ) = capturarDadosDisco()

    try:
        salvarDiagnosticoTelemetria(
            id_maquina=id_maquina,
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
        banco.commit()
        print(
            f"[{janela_hora}] Maquina {id_maquina} ({socket.gethostname()} - {platform.system()}) | "
            f"CPU: {cpu_uso_pct}% (iowait: {cpu_iowait_pct}) | "
            f"RAM: {ram_uso_pct}% (swap: {swap_uso_pct}) | "
            f"Disco: {disco_uso_pct}% (ativ: {disco_atividade_pct}%, "
            f"R: {disco_latencia_leitura_ms}ms, W: {disco_latencia_escrita_ms}ms)"
        )
    except mysql.connector.Error as erro:
        banco.rollback()
        print("Erro ao salvar em diagnostico_telemetria:", erro)


def iniciarLoopAutomatico():
    print("\n===== CAPTURA AUTOMATICA (DIAGNOSTICO) =====")
    print(f"Nova captura a cada {INTERVALO_CAPTURA} segundos.")
    print("Pressione Ctrl+C para parar.")
    try:
        while True:
            inicio = time.time()
            executarCicloColeta()
            restante = INTERVALO_CAPTURA - (time.time() - inicio)
            if restante > 0:
                time.sleep(restante)
    except KeyboardInterrupt:
        print("\nCaptura automatica encerrada.")


if __name__ == "__main__":
    try:
        if "--auto" in sys.argv or os.getenv("MODO_AUTOMATICO", "").lower() == "true":
            iniciarLoopAutomatico()
        else:
            while True:
                print("\n==============================")
                print("    AQUASHIELD - DIAGNOSTICO")
                print("==============================")
                print("MAC:", macFormatado)
                print("\n1 - Capturar dados (1 ciclo)")
                print("2 - Captura automatica")
                print("3 - Sair")

                opcao = input("Escolha uma opcao: ").strip()

                if opcao == "1":
                    executarCicloColeta()
                elif opcao == "2":
                    iniciarLoopAutomatico()
                elif opcao == "3":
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