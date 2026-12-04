

import time
import slack_disco

# ==========================================
# CONFIGURAÇÕES DE SIMULAÇÃO
# ==========================================

ID_MAQUINA = 0
ID_COMPONENTE = 0
HOSTNAME = "MAQUINA-TESTE"

total_enviadas = 0

enviar_original = slack_disco.enviar_mensagem


# ==========================================
# IDENTIFICAR MENSAGENS COMO TESTE
# ==========================================

def enviar_teste(titulo, campos, recomendacao):

    global total_enviadas

    sucesso = enviar_original(
        "[SIMULAÇÃO] " + titulo,
        campos,
        "Teste simulado. Nenhuma ação necessária."
    )

    if not sucesso:
        raise RuntimeError(
            "Falha no envio ao Slack. Teste interrompido."
        )

    total_enviadas += 1

    return True


slack_disco.enviar_mensagem = enviar_teste


# ==========================================
# EXECUTAR E VALIDAR CADA TESTE
# ==========================================

def testar(metrica, estado, valor, limite, esperado):

    anterior = total_enviadas

    print("----------------------------------------")
    print(f"Métrica: {metrica}")
    print(f"Valor: {valor}")
    print(f"Estado: {estado}")

    slack_disco.notificar_disco(
        ID_MAQUINA,
        ID_COMPONENTE,
        HOSTNAME,
        metrica,
        estado,
        valor,
        limite,
        "Teste de integração"
    )

    enviadas = total_enviadas - anterior

    if enviadas != esperado:

        raise RuntimeError(
            f"Esperado: {esperado} envio(s). "
            f"Resultado: {enviadas} envio(s)."
        )

    print("RESULTADO: APROVADO")

    if esperado == 0:
        print("Nenhuma notificação enviada corretamente.")

    time.sleep(2)


# ==========================================
# TESTES DE OCUPAÇÃO
# ==========================================

print("\n===== TESTES DE OCUPAÇÃO =====\n")

testar("Ocupação do disco", "Normal", "75%", "80%", 0)

testar("Ocupação do disco", "Atenção", "85%", "80%", 1)

testar("Ocupação do disco", "Atenção", "87%", "80%", 0)

testar("Ocupação do disco", "Crítico", "95%", "90%", 1)

testar("Ocupação do disco", "Crítico", "96%", "90%", 0)


# ==========================================
# TESTES DE TEMPERATURA
# ==========================================

print("\n===== TESTES DE TEMPERATURA =====\n")

testar("Temperatura do disco", "Normal", "55 °C", "70 °C", 0)

testar("Temperatura do disco", "Alerta", "75 °C", "70 °C", 1)

testar("Temperatura do disco", "Alerta", "77 °C", "70 °C", 0)

testar("Temperatura do disco", "Crítico", "85 °C", "80 °C", 1)

testar("Temperatura do disco", "Crítico", "87 °C", "80 °C", 0)


# ==========================================
# TESTES DE SMART
# ==========================================

print("\n===== TESTES DE SMART =====\n")

testar(
    "Estado SMART",
    "Saudável",
    "Saudável",
    "Falha SMART",
    0
)

testar(
    "Estado SMART",
    "Crítico",
    "Falha detectada",
    "Falha SMART",
    1
)

testar(
    "Estado SMART",
    "Crítico",
    "Falha detectada",
    "Falha SMART",
    0
)


# ==========================================
# RESULTADO FINAL
# ==========================================

print("\n========================================")
print("TODOS OS TESTES FORAM APROVADOS!")
print(f"Total de mensagens enviadas: {total_enviadas}")
print("Total esperado: 5")
print("Nenhum dado real foi alterado.")
print("========================================")