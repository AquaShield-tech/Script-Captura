import os  
import time

from io import BytesIO
from datetime import datetime, timezone
from xml.sax.saxutils import escape
from uuid import uuid4


# ==========================================
# CONFIGURAÇÕES DO SLACK
# ==========================================

_estados = {}
_proxima_tentativa = 0.0
_aviso_configuracao = False


# ==========================================
# GERAR RELATÓRIO PDF
# ==========================================

def gerar_pdf(titulo, campos, recomendacao):

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import (
        getSampleStyleSheet,
        ParagraphStyle
    )

    from reportlab.platypus import (
        SimpleDocTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle
    )

    arquivo = BytesIO()

    documento = SimpleDocTemplate(
        arquivo,
        pagesize=A4,
        rightMargin=40,
        leftMargin=40,
        topMargin=40,
        bottomMargin=40
    )

    elementos = []


    # IDENTIDADE VISUAL

    azul = colors.HexColor("#073442")
    cinza = colors.HexColor("#F1F5F9")
    texto = colors.HexColor("#334155")

    severidade = campos.get("Severidade", "TESTE")

    if severidade == "CRÍTICO":

        cor_severidade = colors.HexColor("#B91C1C")

    elif severidade == "ALERTA":

        cor_severidade = colors.HexColor("#B45309")

    else:

        cor_severidade = azul

    estilos = getSampleStyleSheet()

    estilos.add(
        ParagraphStyle(
            name="CabecalhoAquaShield",
            fontName="Helvetica-Bold",
            fontSize=26,
            leading=32,
            textColor=colors.white
        )
    )

    estilos.add(
        ParagraphStyle(
            name="SubtituloAquaShield",
            fontName="Helvetica",
            fontSize=11,
            leading=16,
            textColor=colors.white
        )
    )

    estilos.add(
        ParagraphStyle(
            name="TituloOcorrencia",
            fontName="Helvetica-Bold",
            fontSize=16,
            leading=22,
            textColor=cor_severidade
        )
    )

    estilos.add(
        ParagraphStyle(
            name="TextoRelatorio",
            fontName="Helvetica",
            fontSize=11,
            leading=17,
            textColor=texto
        )
    )

    estilos.add(
        ParagraphStyle(
            name="CampoTabela",
            fontName="Helvetica-Bold",
            fontSize=10,
            leading=15,
            textColor=azul
        )
    )

    estilos.add(
        ParagraphStyle(
            name="RodapeRelatorio",
            fontName="Helvetica",
            fontSize=9,
            leading=13,
            alignment=1,
            textColor=colors.HexColor("#64748B")
        )
    )


    # CABEÇALHO

    cabecalho = Table(
        [
            [
                Paragraph(
                    "AquaShield",
                    estilos["CabecalhoAquaShield"]
                )
            ],
            [
                Paragraph(
                    "Relatório de monitoramento de disco",
                    estilos["SubtituloAquaShield"]
                )
            ]
        ],
        colWidths=[documento.width]
    )

    cabecalho.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), azul),
            ("LEFTPADDING", (0, 0), (-1, -1), 18),
            ("RIGHTPADDING", (0, 0), (-1, -1), 18),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10)
        ])
    )

    elementos.append(cabecalho)
    elementos.append(Spacer(1, 25))


    # TÍTULO DA OCORRÊNCIA

    elementos.append(
        Paragraph(
            escape(str(titulo)),
            estilos["TituloOcorrencia"]
        )
    )

    elementos.append(Spacer(1, 18))


    # TABELA DE INFORMAÇÕES

    dados_tabela = []

    for nome, valor in campos.items():

        dados_tabela.append([

            Paragraph(
                escape(str(nome)),
                estilos["CampoTabela"]
            ),

            Paragraph(
                escape(str(valor)),
                estilos["TextoRelatorio"]
            )
        ])

    tabela = Table(
        dados_tabela,
        colWidths=[
            documento.width * 0.35,
            documento.width * 0.65
        ]
    )

    tabela.setStyle(
        TableStyle([

            (
                "ROWBACKGROUNDS",
                (0, 0),
                (-1, -1),
                [cinza, colors.white]
            ),

            (
                "LINEBELOW",
                (0, 0),
                (-1, -1),
                0.5,
                colors.HexColor("#CBD5E1")
            ),

            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 12),
            ("RIGHTPADDING", (0, 0), (-1, -1), 12),
            ("TOPPADDING", (0, 0), (-1, -1), 12),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 12)
        ])
    )

    elementos.append(tabela)
    elementos.append(Spacer(1, 25))


    # AÇÃO RECOMENDADA

    elementos.append(
        Paragraph(
            "Ação recomendada",
            estilos["CampoTabela"]
        )
    )

    elementos.append(Spacer(1, 8))

    elementos.append(
        Paragraph(
            escape(str(recomendacao)),
            estilos["TextoRelatorio"]
        )
    )

    elementos.append(Spacer(1, 30))


    # RODAPÉ

    elementos.append(
        Paragraph(
            "AquaShield | Relatório gerado automaticamente",
            estilos["RodapeRelatorio"]
        )
    )

    documento.build(elementos)

    return arquivo.getvalue()


# ==========================================
# ENVIAR PDF AO SLACK
# ==========================================

def enviar_mensagem(titulo, campos, recomendacao):

    global _proxima_tentativa
    global _aviso_configuracao


    # ==========================================
    # CREDENCIAIS DO SLACK
    # ==========================================

    token = os.getenv("SLACK_BOT_TOKEN", "")  

    canal = os.getenv("SLACK_CHANNEL_ID", "")  


    # VALIDAR CONFIGURAÇÕES

    if not token.startswith("xoxb-") or not canal:

        if not _aviso_configuracao:

            print(
                "Slack: configure o token do bot "
                "e o ID do canal no script."
            )

            _aviso_configuracao = True

        return False

    if time.monotonic() < _proxima_tentativa:

        return False


    # IMPORTAR BIBLIOTECAS

    try:

        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError

    except ImportError:

        print(
            "Slack: instale slack-sdk e reportlab."
        )

        _proxima_tentativa = time.monotonic() + 30

        return False

    try:


        # GERAR PDF EM MEMÓRIA

        pdf = gerar_pdf(
            titulo,
            campos,
            recomendacao
        )

        horario = datetime.now(
            timezone.utc
        ).strftime("%Y%m%d_%H%M%S")

        identificador = uuid4().hex[:8]

        nome_arquivo = (
            f"AquaShield_Disco_{horario}_"
            f"{identificador}.pdf"
        )


        # CONECTAR AO SLACK

        cliente = WebClient(
            token=token,
            timeout=10
        )


        # ENVIAR ARQUIVO PDF

        resposta = cliente.files_upload_v2(

            channel=canal,

            file=pdf,

            filename=nome_arquivo,

            title=nome_arquivo,

            initial_comment=(
                titulo
                + "\nRelatório completo disponível "
                "no PDF abaixo."
            ),

            request_file_info=False
        )

        if resposta.get("ok") is True:

            _proxima_tentativa = time.monotonic() + 1

            print(
                "Slack: relatório PDF enviado "
                "com sucesso!"
            )

            return True

        print("Slack: envio do PDF não confirmado.")

    except SlackApiError as erro:

        codigo = erro.response.get(
            "error",
            "erro_desconhecido"
        )

        print(f"Slack: erro no envio ({codigo}).")

        if erro.response.status_code == 429:

            try:

                espera = max(
                    1,
                    int(
                        erro.response.headers.get(
                            "Retry-After",
                            "30"
                        )
                    )
                )

            except (ValueError, TypeError):

                espera = 30

            _proxima_tentativa = (
                time.monotonic() + espera
            )

            print(
                "Slack: limite de requisições atingido."
            )

            return False

    except ImportError:

        print(
            "PDF: instale a biblioteca reportlab."
        )

    except Exception as erro:

        print(
            "Slack/PDF: falha no processamento "
            f"({type(erro).__name__})."
        )

    _proxima_tentativa = time.monotonic() + 30

    return False


# ==========================================
# CONTROLAR NOTIFICAÇÕES DUPLICADAS
# ==========================================

def notificar_disco(
    id_maquina,
    id_componente,
    hostname,
    metrica,
    estado,
    valor,
    limite,
    recomendacao
):

    niveis = {

        "Normal": 0,

        "Atenção": 1,

        "Alerta": 1,

        "Crítico": 2
    }

    nivel = niveis.get(estado)

    if nivel is None:

        return

    chave = (
        id_maquina,
        id_componente,
        metrica
    )

    anterior = _estados.get(chave, 0)

    if nivel <= anterior:

        _estados[chave] = nivel

        return

    severidade = (
        "CRÍTICO" if nivel == 2 else "ALERTA"
    )

    campos = {

        "Máquina":
            f"{hostname} (ID {id_maquina})",

        "Componente":
            f"Disco (ID {id_componente})",

        "Métrica":
            metrica,

        "Severidade":
            severidade,

        "Valor atual":
            valor,

        "Limite / condição":
            limite,

        "Horário (UTC)":
            datetime.now(timezone.utc).strftime(
                "%d/%m/%Y %H:%M:%S"
            )
    }

    sucesso = enviar_mensagem(
        f"AquaShield | {severidade} - {metrica}",
        campos,
        recomendacao
    )

    if sucesso:

        _estados[chave] = nivel


# ==========================================
# TESTE MANUAL DE INTEGRAÇÃO
# ==========================================

if __name__ == "__main__":

    import argparse

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--teste",
        action="store_true"
    )

    args = parser.parse_args()

    if args.teste:

        sucesso = enviar_mensagem(

            "[SIMULAÇÃO] AquaShield | TESTE de PDF",

            {

                "Máquina":
                    "MAQUINA-TESTE",

                "Componente":
                    "Disco",

                "Métrica":
                    "Ocupação do disco",

                "Severidade":
                    "CRÍTICO",

                "Valor atual":
                    "95%",

                "Limite / condição":
                    "90%",

                "Tipo":
                    "Teste manual (não é alerta real)",

                "Horário (UTC)":
                    datetime.now(timezone.utc).strftime(
                        "%d/%m/%Y %H:%M:%S"
                    )
            },

            "Teste simulado. Nenhuma ação necessária."
        )

        raise SystemExit(0 if sucesso else 1)

    parser.print_help()