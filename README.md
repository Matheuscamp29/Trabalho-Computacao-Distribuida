# Contador de produtos em prateleira (distribuído)

Você manda uma foto da prateleira e o nome do produto ("caixa de leite", "garrafa de água"...) e a API devolve quantas unidades achou e onde cada uma está. Por baixo é SLIC (segmentação) + CLIP (reconhecimento zero-shot) + watershed pra separar objetos encostados. Não precisa treinar nada.

O processamento pesado não roda na API: ela coordena dois (ou mais) workers, que podem estar em outras máquinas da rede.

## Como funciona

1. A API recebe a foto em `POST /contar`, reduz pra `lado_max` e corta em 4 blocos (grade 2x2) com 20% de sobreposição, pra nenhum objeto da borda ficar cortado ao meio.
2. Manda os 4 blocos em paralelo pros workers, alternando: blocos 0 e 2 pro primeiro, 1 e 3 pro segundo. Cada envio leva os cabeçalhos `X-Task-Id` e `X-Lamport-Timestamp`. Cada bloco recebe uma quantidade de superpixels proporcional à área dele (uns 36% de `segmentos`), pra cada superpixel ter o mesmo tamanho que teria na imagem inteira.
3. Cada worker roda SLIC + CLIP no seu bloco e devolve uma máscara binária (bytes 0/1), sem JSON, pra economizar banda.
4. A API costura só a zona central de cada máscara numa máscara do tamanho da imagem, separa objetos colados e conta.
5. Se um worker cair, travar ou devolver erro, a API manda o bloco pra outro worker, até 3 tentativas por bloco. Só responde 503 quando um bloco esgota as tentativas ou não sobra worker vivo. Nunca sai contagem parcial. Os detalhes estão em [Tratamento de falhas](#tratamento-de-falhas).

Como as pastas estão organizadas:

```text
api.py                      a API Flask: só coordena, não carrega o CLIP
distribuido/
  distributed_manager.py    corta a imagem, envia os blocos, reenvia os que falham, costura as máscaras
  failure_detector.py       heartbeat: classifica cada worker em vivo, suspeito ou morto
  worker.py                 servidor Flask que carrega o CLIP e atende /process_tile
  fault_injection.py        falhas de propósito no worker, pra testar (desligado por padrão)
  logical_clock.py          relógio de Lamport (um contador por processo)
visao/
  pipeline.py               carregar -> SLIC -> CLIP -> máscara -> contagem
  segmentation.py           superpixels (SLIC)
  classifier.py             CLIP: carrega o modelo e pontua cada superpixel
  counter.py                máscara, separação de objetos colados e contagem
  translations.py           dicionário português -> inglês dos produtos
  visualization.py          figuras das etapas
scripts/
  contar_local.py           mesma contagem em uma máquina só, pela linha de comando
  testar_falhas.py          roda um pedido em cada cenário de falha e mostra o que a API fez
  medir_desempenho.py       mede o tempo em uma máquina e no modo distribuído e monta a tabela
infra/
  main.tf                   máquinas, chave SSH e regras de rede na AWS
  variables.tf              opções: região, IP liberado, quantidade de workers
  outputs.tf                endereços que o Terraform mostra no final
  inicializa.sh             instala e liga o programa em cada máquina
imagens/                    fotos de exemplo e um resultado.png de amostra
tests/                      testes sem CLIP, com workers falsos
```

Os comandos abaixo rodam sempre a partir da pasta raiz do projeto.

## Rodando na sua máquina

Precisa de Python 3.10 ou mais novo.

```
git clone https://github.com/Matheuscamp29/Trabalho-Computacao-Distribuida.git
cd Trabalho-Computacao-Distribuida
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements-api.txt
```

Se for Linux, instala o torch antes com `pip install torch --index-url https://download.pytorch.org/whl/cpu`, senão o pip baixa 3 GB de CUDA à toa.

Abra três terminais na pasta do projeto, com o venv ativado em cada um:

```text
Terminal 1: PORT=8001 WORKER_ID=worker1 python -m distribuido.worker
Terminal 2: PORT=8002 WORKER_ID=worker2 python -m distribuido.worker
Terminal 3: python api.py
```

No PowerShell é `$env:PORT=8001; $env:WORKER_ID="worker1"; python -m distribuido.worker`.

Na primeira vez cada worker baixa o modelo CLIP (uns 600 MB), então demora um pouco pra subir. Quando aparecer `CLIP ... carregado` no terminal, tá pronto. Cada worker usa uns 1,5 GB de RAM com o modelo carregado, então reserve memória pros dois. A API sobe na hora porque não carrega modelo nenhum. O padrão de `WORKER_URLS` é `http://127.0.0.1:8001,http://127.0.0.1:8002`.

Confere se a API enxerga os workers:

```bash
curl http://localhost:8000/health
```

Tem que voltar `"status": "ok"` e os dois workers como `vivo`. Nos primeiros segundos, enquanto os workers ainda carregam o modelo, eles aparecem como `suspeito` ou `morto`.

E manda uma foto:

```bash
curl -F "imagem=@imagens/images.jpg" -F "objeto=garrafa de agua" http://localhost:8000/contar
```

No PowerShell, use `curl.exe` no lugar de `curl`. Os logs da API mostram pra qual worker cada bloco foi; os logs dos workers mostram os blocos recebidos.

## Duas máquinas na mesma rede

Rode um worker em cada máquina, libere a porta 8001 no firewall e aponte a API pros IPs deles:

```bash
# em cada máquina
PORT=8001 WORKER_ID=worker1 python -m distribuido.worker

# na máquina da API
export WORKER_URLS="http://IP_DA_MAQUINA_1:8001,http://IP_DA_MAQUINA_2:8001"
python api.py
```

```powershell
$env:WORKER_URLS = "http://IP_DA_MAQUINA_1:8001,http://IP_DA_MAQUINA_2:8001"
python api.py
```

## Rodando na AWS

A pasta `infra/` tem o Terraform que cria tudo: uma máquina pra API, uma pra cada worker e as regras de rede. Cada máquina baixa o código deste repositório, instala as dependências e liga o programa sozinha.

A AWS cobra por hora ligada. Com 4 workers dá perto de US$ 0,22 por hora, então derrube tudo quando terminar.

### Preparando

Só precisa fazer uma vez:

1. Tenha uma conta na AWS no plano pago, porque a máquina dos workers (`t3.medium`) não entra no plano gratuito. O crédito de conta nova vale nos dois.
2. Instale o [Terraform](https://developer.hashicorp.com/terraform/install) 1.5 ou mais novo e o [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
3. No IAM, crie um usuário com as permissões `AmazonEC2FullAccess` e `AmazonSSMReadOnlyAccess` e gere uma chave de acesso pra ele.
4. Rode `aws configure --profile pessoal` e cole a chave. O Terraform procura o perfil com esse nome.
5. Confira se existe uma chave SSH em `~/.ssh/id_ed25519.pub`. Se não existir, crie com `ssh-keygen -t ed25519`.
6. Crie o arquivo `infra/terraform.tfvars`, que fica fora do git:

```hcl
meu_ip             = "203.0.113.10/32"
regiao             = "us-east-2"
quantidade_workers = 4
```

- `meu_ip`: o IP da sua rede com `/32` no final. Pra descobrir, `curl https://checkip.amazonaws.com`. Só ele acessa as máquinas. Pra liberar a API e os workers pra mais alguém, acrescente `outros_ips = ["IP_DA_PESSOA/32"]`.
- `regiao`: conta nova com endereço no Brasil só funciona em `us-east-2`. Em outra região o Terraform para com erro 403.
- `quantidade_workers`: escolha antes de subir. Pra mudar depois, derrube e suba de novo, porque a API só recebe a lista de workers quando é criada.

As máquinas rodam o código que está na `main` do GitHub, não o do seu computador. Pra usar outra branch ou um fork, defina `branch` e `repositorio` no mesmo arquivo. As outras opções estão em `infra/variables.tf`.

### Subindo

```bash
terraform -chdir=infra init
terraform -chdir=infra apply
```

Digite `yes` quando ele pedir. No final aparecem os endereços: `api` é a máquina da API e `workers` são os workers em ordem, começando pelo `worker1`. Pra ver de novo, rode `terraform -chdir=infra output`.

As máquinas ainda levam de 5 a 10 minutos instalando tudo. Nesse tempo é normal o comando abaixo não conectar ou mostrar worker como `morto`. Quando vier `"status": "ok"` e todos os workers como `vivo`, tá pronto:

```bash
curl http://IP_DA_API:8000/health
```

Daí em diante é igual a rodar na sua máquina, só muda o endereço:

```bash
curl -F "imagem=@imagens/images.jpg" -F "objeto=garrafa de agua" http://IP_DA_API:8000/contar
```

Se o seu IP mudar, troque o `meu_ip` e rode o `apply` de novo. Só a regra de rede muda, as máquinas continuam no ar.

### Falhas e medições na AWS

Os workers criados pelo Terraform já sobem com `PERMITIR_FALHAS=1`. Pra travar o `worker2` por 15 segundos e ver outro worker assumir o bloco dele:

```bash
curl -X POST -d modo=congelar -d segundos=15 http://IP_DO_WORKER2:8001/falha
curl -F "imagem=@imagens/images.jpg" -F "objeto=garrafa de agua" http://IP_DA_API:8000/contar
```

A `quantidade` sai igual à de antes, e um dos blocos aparece com `"tentativas": 2`.

O resto passa por SSH, liberado só pro `meu_ip`. Se não conectar, tente de outra rede, porque algumas bloqueiam a porta 22.

```bash
# log da API ao vivo
ssh ubuntu@IP_DA_API 'sudo journalctl -u contador -f'

# todos os cenários de falha
ssh ubuntu@IP_DA_API 'cd /opt/app && venv/bin/python -m scripts.testar_falhas'

# passo "local" da medição de desempenho, dentro de um worker
mkdir -p medicoes
ssh ubuntu@IP_DO_WORKER1 'cd /opt/app && sudo systemctl stop contador && sudo venv/bin/python -m scripts.medir_desempenho local; sudo systemctl start contador' > medicoes/local.json
```

Os outros dois passos da medição rodam do seu computador, como em [Medindo o desempenho](#medindo-o-desempenho), com `--api http://IP_DA_API:8000`.

### Derrubando

```bash
terraform -chdir=infra destroy
```

Digite `yes` e espere o `Destroy complete!`. Até isso aparecer, a AWS continua cobrando.

## Relógio lógico de Lamport

Cada processo tem seu próprio contador, começando em zero. Ao enviar uma mensagem, incrementa o contador (`tick`). Ao receber uma mensagem com timestamp `T`, atualiza pra `max(contador_local, T) + 1` (`receive`). Isso registra a ordem causal das mensagens mesmo que os relógios físicos das máquinas sejam diferentes.

A API identifica cada bloco por `X-Task-Id` e manda seu contador em `X-Lamport-Timestamp`. O worker devolve os mesmos cabeçalhos com seu novo timestamp, mais `X-Worker-Id` e `X-In-Reply-To`, que repete o timestamp do envio que ele está respondendo. Nos logs, procure as linhas `SEND` e `RECEIVE` com o mesmo `task`: o `RECEIVE` do worker sempre tem timestamp maior que o `SEND` da API, e o `RECEIVE` da API é maior que o `SEND` do worker. Os números exatos dependem da ordem de execução paralela. Exemplo pra um bloco:

```text
[api] SEND task=abc-0 tentativa=1 worker=http://127.0.0.1:8001 lamport=1
[worker1] RECEIVE task=abc-0 remote=1 lamport=2
[worker1] SEND task=abc-0 lamport=3
[api] RECEIVE task=abc-0 tentativa=1 worker=http://127.0.0.1:8001 remote=3 lamport=4
```

O heartbeat do detector de falhas não entra no relógio. Só a mudança de estado de um worker conta como evento e ganha timestamp.

## Tratamento de falhas

A API parte do princípio de que qualquer worker pode cair, travar ou responder errado no meio de um pedido. O que ela faz, tudo escrito à mão em `distribuido/`:

- **Detector de falhas.** A cada segundo a API chama o `/health` de cada worker (heartbeat). Uma falha deixa o worker `suspeito`; três seguidas, `morto`. Qualquer resposta devolve ele pra `vivo`. Erro de conexão no envio de um bloco também conta como falha. Worker morto não recebe bloco novo.
- **Reenvio.** Se o envio de um bloco dá erro de conexão, estoura o tempo, volta com erro HTTP ou com resposta inválida, a API manda o mesmo bloco de novo, de preferência pra um worker que ainda não tentou aquele bloco. São até 3 tentativas, com pausa de 0,5 s antes da segunda e 1 s antes da terceira.
- **Abandono.** Se o detector dá como morto um worker que está com um bloco em andamento, a API não espera o tempo limite: abandona aquela tentativa na hora e reenvia.
- **Resposta atrasada.** A tentativa abandonada pode acabar respondendo depois, se o worker só estava travado. A API guarda, pra cada bloco, o timestamp de Lamport do último envio, e só aceita a resposta que traz esse timestamp em `X-In-Reply-To`. Resposta de um envio mais antigo é descartada.
- **Resposta inválida.** Além do status 200, a API confere `X-Task-Id`, `X-In-Reply-To`, se o timestamp do worker é maior que o do envio e se a máscara tem o tamanho do bloco. Qualquer diferença vira reenvio.
- **Limite por worker.** Cada worker recebe no máximo 2 blocos ao mesmo tempo. Quando um cai, os blocos dele esperam vaga no outro em vez de sobrecarregar a máquina.
- **Um worker só.** Com um único worker vivo o sistema continua respondendo, só mais devagar. Se não sobrar nenhum, a resposta é 503 na hora.

O worker não guarda estado e a máscara de um bloco é sempre a mesma pra mesma entrada. Por isso processar um bloco duas vezes não muda o resultado, só gasta tempo de máquina.

Um worker travado no meio do pedido aparece assim no log da API (execução real, com os dois workers na mesma máquina):

```text
[api] SEND task=faf2bd792d41-1 tentativa=1 worker=http://127.0.0.1:8002 lamport=125
[api] DETECTOR worker=http://127.0.0.1:8002 vivo->suspeito lamport=128 motivo=sem resposta ao heartbeat
[api] DETECTOR worker=http://127.0.0.1:8002 suspeito->morto lamport=129 motivo=sem resposta ao heartbeat
[api] ABANDON task=faf2bd792d41-1 worker=http://127.0.0.1:8002 lamport=131 motivo=worker declarado morto
[api] SEND task=faf2bd792d41-1 tentativa=2 worker=http://127.0.0.1:8001 lamport=133
[api] RECEIVE task=faf2bd792d41-1 tentativa=2 worker=http://127.0.0.1:8001 remote=139 lamport=140
[api] DETECTOR worker=http://127.0.0.1:8002 morto->vivo lamport=142 motivo=voltou a responder
[api] RECEIVE task=faf2bd792d41-1 tentativa=1 worker=http://127.0.0.1:8002 remote=129 lamport=143
[api] DISCARD task=faf2bd792d41-1 tentativa=1 worker=http://127.0.0.1:8002 lamport=144 motivo=resposta atrasada: responde ao envio 125, o envio vigente é 133
```

Dá pra ajustar o comportamento com variáveis de ambiente na API:

| Variável | Padrão | O que controla |
|---|---|---|
| `TIMEOUT_S` | 300 | segundos de espera pela resposta de um bloco |
| `TIMEOUT_CONEXAO_S` | 3 | segundos pra abrir a conexão com o worker |
| `MAX_TENTATIVAS` | 3 | envios por bloco antes de desistir |
| `ESPERA_S` | 0.5 | pausa antes da segunda tentativa; dobra a cada nova |
| `LIMITE_POR_WORKER` | 2 | blocos simultâneos por worker |
| `HEARTBEAT_S` | 1 | intervalo entre heartbeats |
| `TIMEOUT_HEARTBEAT_S` | 1.5 | segundos de espera por um heartbeat |
| `FALHAS_PARA_MORTO` | 3 | falhas seguidas até o worker ser dado como morto |

### Testando as falhas

O worker tem a rota `POST /falha`, que arma uma falha pro próximo bloco que chegar. Ela só funciona se o worker subir com `PERMITIR_FALHAS=1`; sem isso responde 403. Os modos:

- `erro`: responde 500.
- `corromper`: devolve a máscara com um byte a menos.
- `atraso`: espera `segundos` antes de processar.
- `congelar`: para de responder por `segundos`, inclusive no `/health`, e depois processa e responde normalmente.
- `morrer`: encerra o processo.
- `nenhuma`: desarma.

O campo `vezes` (padrão 1) diz quantos blocos a falha atinge. Por exemplo, pra travar o segundo worker por 20 segundos no meio de um pedido:

```bash
curl -X POST -d modo=congelar -d segundos=20 http://localhost:8002/falha
curl -F "imagem=@imagens/images.jpg" -F "objeto=garrafa de agua" http://localhost:8000/contar
```

Pra rodar todos os cenários em sequência e ver o resumo:

```bash
python -m scripts.testar_falhas
```

Saída de uma execução com a API e os dois workers na mesma máquina:

```text
cenário                                    http  qtd  tentativas  quem respondeu                       tempo  resultado
sem falha                                   200    4  1 1 1 1     worker1 worker2 worker1 worker2      22.0s  ok
um worker devolve erro em um bloco          200    4  1 2 1 1     worker1 worker1 worker1 worker2      21.4s  ok
um worker devolve resposta corrompida       200    4  1 2 1 1     worker1 worker1 worker1 worker2      28.5s  ok
um worker congela no meio do pedido         200    4  1 2 1 2     worker1 worker1 worker1 worker1      17.0s  ok
um worker cai no meio do pedido             200    4  1 2 1 2     worker1 worker1 worker1 worker1      21.0s  ok
todos os workers caem                       503    -  -           -                                     1.5s  ok
sem falha, depois da volta dos workers      200    4  1 1 1 1     worker1 worker2 worker1 worker2      29.0s  ok
cenários fora do esperado: 0
```

O script precisa alcançar a API e os workers, então rode na mesma rede deles. Nos cenários em que o worker morre, ele tem que voltar sozinho. Pra isso, suba cada worker dentro de um laço:

```bash
while true; do PORT=8002 WORKER_ID=worker2 PERMITIR_FALHAS=1 python -m distribuido.worker; sleep 1; done
```

Também dá pra provocar falha sem a rota: `Ctrl+C` num worker simula queda, e `kill -STOP <pid>` seguido de `kill -CONT <pid>` simula uma máquina travada que depois volta.

## Medindo o desempenho

O script `scripts/medir_desempenho.py` compara o tempo da contagem em uma máquina só com o modo distribuído. São três passos, e cada um gera ou lê um arquivo JSON:

```bash
mkdir -p medicoes
python -m scripts.medir_desempenho local > medicoes/local.json
python -m scripts.medir_desempenho distribuido --api http://localhost:8000 --workers 1 2 4 > medicoes/distribuido.json
python -m scripts.medir_desempenho tabela medicoes/local.json medicoes/distribuido.json
```

- `local` carrega o CLIP e roda a contagem inteira no próprio processo, sem API nem workers. Rode numa máquina igual à dos workers, pra comparação ser justa.
- `distribuido` chama o `/contar` da API com 1, 2 e 4 workers. Quem escolhe quantos workers o pedido usa é o campo `workers` do `/contar`, então não precisa subir a API de novo a cada rodada.
- `tabela` junta os dois arquivos e calcula o ganho: tempo em uma máquina dividido pelo tempo distribuído.

Cada foto roda uma vez de aquecimento, que não conta, e depois 5 vezes medidas (`--repeticoes`). O tempo é o mesmo `tempo_ms` da API, medido dentro do programa, sem o carregamento do modelo e sem a rede entre você e a API. O progresso aparece no terminal e o JSON sai na saída padrão, por isso o `>`.

A coluna `previsto` da tabela é uma conta simples que serve de referência. Com a margem de 20%, cada bloco tem 36% da área da foto, e os 4 somam 144%. Se o tempo fosse proporcional à área e cada worker processasse seus blocos um depois do outro, o ganho seria 0,69 com 1 worker, 1,39 com 2 e 2,78 com 4. A coluna `contagem` mostra se dividir a foto mudou o resultado, e `reenvios` avisa se alguma execução teve bloco reenviado, o que distorce o tempo.

## Usando na sua aplicação

É um POST multipart em `/contar` com dois campos: `imagem` (o arquivo) e `objeto` (o texto).

```js
const form = new FormData();
form.append("imagem", arquivo);          // File do <input type="file">
form.append("objeto", "caixa de leite");

const res = await fetch("http://localhost:8000/contar", { method: "POST", body: form });
const dados = await res.json();
```

Volta assim:

```json
{
  "objeto": "caixa de leite",
  "objeto_en": "milk carton",
  "quantidade": 2,
  "instancias": [
    { "id": 1, "caixa": { "x": 1613, "y": 288, "largura": 180, "altura": 259 }, "centro": { "x": 1696, "y": 430 }, "area_px": 28097 },
    { "id": 2, "caixa": { "x": 1586, "y": 547, "largura": 118, "altura": 182 }, "centro": { "x": 1655, "y": 643 }, "area_px": 16145 }
  ],
  "imagem_original": { "largura": 1800, "altura": 2400 },
  "imagem_processada": { "largura": 750, "altura": 1000 },
  "parametros": { "limiar": 0.6, "segmentos": 600, "compacidade": 10.0, "area_min": 0.003, "sensibilidade": 0.06, "janela": 0.08, "lado_max": 1000, "separar": true },
  "distribuicao": [
    { "bloco": 0, "worker": "worker1", "tentativas": 1, "tempo_ms": 4210 },
    { "bloco": 1, "worker": "worker2", "tentativas": 1, "tempo_ms": 4190 },
    { "bloco": 2, "worker": "worker1", "tentativas": 1, "tempo_ms": 4380 },
    { "bloco": 3, "worker": "worker2", "tentativas": 1, "tempo_ms": 4405 }
  ],
  "tempo_ms": 4500
}
```

`distribuicao` mostra, pra cada bloco, qual worker respondeu, quantos envios foram necessários e quanto tempo levou. `tentativas` maior que 1 quer dizer que houve reenvio.

As coordenadas são em pixels da imagem que você mandou, então dá pra desenhar os retângulos direto por cima dela no front. CORS tá liberado, pode chamar do navegador.

O limite de tamanho da foto é 20 MB; dá pra mudar com a variável de ambiente `TAMANHO_MAX_MB` antes de subir a API.

Outras rotas:

- `GET /health`: diz o estado de cada worker segundo o detector de falhas (`vivo`, `suspeito` ou `morto`). O `status` é `ok` com todos vivos, `indisponivel` com todos mortos e `degradado` no resto.
- `GET /objetos`: lista os nomes em português que a API já traduz. O que não estiver na lista é usado como veio, então em inglês funciona melhor ("milk carton").
- `POST /contar/figura`: mesma entrada do `/contar`, mas devolve um PNG com a foto, a máscara costurada dos workers e as instâncias numeradas. Mandar `figura=true` no `/contar` inclui esse PNG em base64 no campo `figura_png_base64`.

Parâmetros opcionais, todos via form-data:

- `limiar` (0.6): probabilidade mínima pra um pedaço da imagem ser o objeto. Baixe se faltou objeto, suba se veio objeto errado.
- `segmentos` (600): quantidade de superpixels SLIC pra imagem inteira; cada bloco recebe a parte proporcional à área dele. Mais = bordas mais precisas, mais lento.
- `compacidade` (10): SLIC, maior = formas mais regulares.
- `sensibilidade` (0.06): separação de objetos colados. Menor = separa mais.
- `area_min` (0.003): ignora regiões menores que essa fração da imagem.
- `janela` (0.08): tamanho mínimo da janela de contexto do CLIP (fração do lado menor).
- `lado_max` (1000): a imagem é reduzida pra esse lado máximo antes de ser cortada.
- `separar` (true): false = não tenta separar objetos encostados.
- `workers` (todos): quantos workers o pedido usa, contando do primeiro da lista `WORKER_URLS`. Serve pra medir o desempenho com menos workers sem reconfigurar a API.

## Testes

```bash
python -m unittest
```

Os testes não carregam o CLIP. Eles usam workers falsos pra conferir o protocolo: rodízio dos blocos, cabeçalhos, relógio de Lamport, detector de falhas, reenvio pra outro worker, descarte de resposta atrasada, limite por worker, falhas injetadas, o formato da resposta e as contas do script de medição.

## Uma máquina só (linha de comando)

```
python -m scripts.contar_local imagens/images.jpg "garrafa de agua"
python -m scripts.contar_local imagens/prateleira.jpg "leite condensado" --limiar 0.4 --sensibilidade 0.06
```

Roda a mesma contagem sem workers e gera um `resultado.png` com as quatro etapas lado a lado. Imprime o tempo de processamento em ms, sem contar o carregamento do modelo, na mesma medida do `tempo_ms` da API. Serve de base pra comparar com o modo distribuído.

## Relatório

O relatório está em `relatorio.pdf`.

Os slides da apresentação estão em `apresentacao.pdf`.
