# Painel MERS-CoV — acompanhamento de surtos

Painel público, em português, no modelo dos painéis de acompanhamento de surtos
(estilo Johns Hopkins de 2020): mapa, lista de locais, totais, linha do tempo e
gráficos. Site estático, sem build, hospedável de graça no GitHub Pages e
retroalimentado por GitHub Actions a cada 30 minutos.

**Não é fonte oficial de saúde.** Para decisões, use a OMS e as autoridades locais.
Cada número da página tem fonte e data ao lado, com link.

## O que ele mostra

- **Surtos atuais acompanhados (oficial):** somente casos confirmados por informe
  oficial. Baseline curado até "20/12/2026": Urumqi, China (3 confirmados, 1 morte,
  367 contatos), Arábia Saudita em 2026 (9 confirmados, 2 mortes) e Catar em 2026
  (2 confirmados, 0 mortes relatadas no informe).
- **Sinais recentes:** coleta automática de feeds da OMS (Disease Outbreak News),
  do ECDC e de notícias em português, inglês, espanhol, alemão e francês.
  Relatos da imprensa — incluindo suspeitos — aparecem com selo de status e
  **nunca entram nos totais**.
- **Histórico desde 2012:** acumulado oficial da OMS por país (2.649 casos,
  967 mortes, 27 países até "20/12/2026"), em camada separada e desligável no mapa.
- **Linha do tempo do surto de Urumqi** e gráficos (países históricos e informes
  oficiais de 2026).

## Regras duras de dados

- Toda data citada no repositório e no painel vem entre aspas duplas, no formato "XX/XX/XXXX".

Estas regras são o coração do painel e têm testes automatizados
(`tests/test_collect.py`):

1. **Oficial e mídia nunca são somados.** Números de imprensa não entram em
   nenhum total principal.
2. **Ausência de relato é "sem relato", nunca zero.** Zero só aparece quando a
   fonte oficial relatou zero (ex.: nenhum caso secundário entre os contatos
   que concluíram a observação em Urumqi).
3. **Todo número exibido tem fonte e data ao lado**, com link.
4. **Extração automática de números só com padrão estrito** junto à palavra-chave
   (confirmados/suspeitos/mortes e equivalentes), incluindo números por extenso
   de um a vinte em português e inglês. Teto de sanidade de 1.000 por relato;
   anos e percentuais são rejeitados; mortes não podem passar de confirmados
   no mesmo relato. Número reprovado vira **"relato sem número confiável"** e
   não entra em tabela nenhuma.
5. **Reconciliação explícita:** os casos por país somam exatamente 2.649; as
   mortes por país somam 963 contra 967 do total da OMS. A página exibe a linha
   "Diferença de reconciliação entre tabela por país e total OMS: 4 mortes"
   (parte conhecida: Coreia do Sul tem 36 mortes na tabela por país e 38 no
   escritório regional da OMS), em vez de esconder a diferença.
6. **Status do relato:** sinal da imprensa nasce "relatado, aguardando
   confirmação oficial". Quando fonte oficial (who.int, ecdc.europa.eu,
   domínios governamentais) publica sobre o mesmo local, o sinal é marcado
   "confirmado por fonte oficial", sem apagar o relato original.

## Falhas dos painéis existentes que este painel corrige

### Open Outbreak

- Tabela com números extraídos errados (mortes "175 216", 9 confirmados).
  → Extração estrita com teto de sanidade e testes que reproduzem esse caso.
- Coluna oficial vazia apesar de existir informe da OMS.
  → Baseline oficial curado, sempre preenchido, com fonte e data.
- "Hospitalizados 3", quando o informe diz 1 recuperado, 1 internado em melhora
  e 1 morto. → Situação dos pacientes vem do informe oficial, não de extração.
- "Suspeitos 0" confundindo ausência de relato com zero.
  → Ausência é "sem relato".
- Contaminação entre surtos (contatos da China na página da Arábia Saudita).
  → Cada sinal carrega o próprio local detectado; confirmação oficial só liga
  sinais do mesmo local.

### OMS (painel oficial MERS-CoV)

- Só confirmados oficiais, sem sinais precoces/suspeitos da imprensa.
  → Seção própria de sinais, separada e com selo de status.
- Sem foco no surto atual por cidade; acumulado desde 2012 domina a tela.
  → Surto atual primeiro (cidade, contatos, detalhe); histórico em camada
  separada e desligável.
- Sem linha do tempo do surto. → Linha do tempo de Urumqi na página.

### Avicena (MERS Tracker)

- Foto estática de "20/12/2026", sem feed automático visível.
  → Coleta a cada 30 minutos, com data da última coleta e estado de cada
  fonte visíveis na página.
- Sem suspeitos e sem linha do tempo; histórico domina.
  → Suspeitos relatados com selo e linha do tempo do surto.

## Como funciona

```
index.html                  página única (CSS/JS embutidos, mapa-múndi plano próprio, sem CDN)
data/world.json             contornos dos países (Natural Earth 1:110m, domínio público)
data/official.json          baseline oficial curado (surtos atuais, histórico, linha do tempo)
data/signals.json           sinais coletados (gerado por scripts/collect.py)
data/meta.json              última coleta e estado de cada fonte (gerado)
scripts/collect.py          coletor Python 3, somente biblioteca padrão
tests/test_collect.py       testes das regras duras (unittest)
.github/workflows/update.yml  coleta a cada 30 min + commit se data/ mudou
```

Fontes do coletor:

- API OData da OMS: `https://www.who.int/api/news/diseaseoutbreaknews`
- RSS do ECDC (duas taxonomias)
- Google News RSS em pt/en/es/de/fr com buscas de MERS-CoV

O coletor filtra por palavras-chave de MERS, classifica oficial x mídia pelo
domínio da fonte (não do agregador), extrai números pelas regras acima,
deduplica por URL normalizada e título similar, mescla com o histórico
existente (máximo de 300 sinais) e grava `data/meta.json` com o estado de
cada fonte. Falha de uma fonte não derruba as outras nem apaga dados; se a
rede falhar totalmente, os arquivos existentes são mantidos e o script sai
com código 0 registrando o erro no meta.

## Como publicar no GitHub Pages (grátis)

1. Crie um repositório público no GitHub e envie estes arquivos para a branch `main`.
2. No repositório, abra **Settings → Pages**.
3. Em "Build and deployment", escolha **Deploy from a branch**, branch `main`,
   pasta **/ (root)** e salve.
4. Em alguns minutos o painel estará em
   `https://SEU-USUARIO.github.io/NOME-DO-REPOSITORIO/`.
5. A coleta automática já vem ligada pelo workflow em `.github/workflows/update.yml`
   (confira na aba **Actions** se os workflows estão habilitados no repositório).

Para testar localmente:

```bash
python3 -m http.server 8000
# abra http://localhost:8000
python3 scripts/collect.py            # roda uma coleta agora
python3 -m unittest discover -s tests # roda os testes
```

Abrir o `index.html` direto do disco não funciona para os dados (o navegador
bloqueia a leitura dos JSON); sirva por HTTP ou use o GitHub Pages.

## Limites honestos

- O cron do GitHub Actions pode atrasar; "a cada 30 minutos" é o pedido, não
  garantia de pontualidade. Agendamentos podem ser desativados após 60 dias
  sem atividade no repositório.
- Relatos da imprensa são sinais, não confirmações. A extração de números é
  conservadora de propósito: prefere "sem número confiável" a publicar número
  errado. Alguns relatos verdadeiros ficarão sem número extraído.
- O baseline oficial (`data/official.json`) é curado à mão a partir dos
  informes da OMS; quando sair informe novo com números novos, ele precisa ser
  atualizado (os sinais automáticos mostram o informe assim que ele aparece,
  mas não alteram os totais oficiais sozinhos — isso é deliberado).
- A detecção de local dos sinais é por palavras-chave no título/resumo; um
  relato pode ficar sem local ou, raramente, com local aproximado. O link da
  fonte está sempre ao lado para conferência.
- Google News RSS pode mudar formato ou limitar acesso; se uma fonte falhar,
  a página mostra a falha e mantém os dados anteriores.
