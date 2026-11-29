# Controle de Acesso: Sistema Híbrido de Reconhecimento Facial

<p align="center">
  <img src="https://img.shields.io/badge/C-A8B9CC?style=flat-square&logo=c&logoColor=black" alt="C" />
  <img src="https://img.shields.io/badge/C++-00599C?style=flat-square&logo=cplusplus&logoColor=white" alt="C++" />
  <img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/OpenCV-5C3EE8?style=flat-square&logo=opencv&logoColor=white" alt="OpenCV" />
  <img src="https://img.shields.io/badge/Hardware-ESP32-E7352C?style=flat-square&logo=espressif&logoColor=white" alt="ESP32" />
</p>

Projeto desenvolvido para as disciplinas de Processamento de Imagens e Sistemas de Tempo Real.

**Linguagens:** C/C++ (firmware das duas ESP32, via Arduino IDE) e Python (captura, pré-processamento e geração do banco de rostos).

---

## Sumário

1. [Resumo](#1-resumo)  
2. [Objetivos](#2-objetivos)  
3. [Visão geral da arquitetura](#3-visão-geral-da-arquitetura)  
4. [Fundamentação teórica](#4-fundamentação-teórica)  
5. [Desenvolvimento: linha do tempo do projeto](#5-desenvolvimento-linha-do-tempo-do-projeto)  
6. [Hardware e esquema elétrico](#6-hardware-e-esquema-elétrico)  
7. [Estrutura do repositório](#7-estrutura-do-repositório)  
8. [Como reproduzir o projeto](#8-como-reproduzir-o-projeto)  
9. [Auditoria de acessos](#9-auditoria-de-acessos)  
10. [Limitações conhecidas e trabalhos futuros](#10-limitações-conhecidas-e-trabalhos-futuros)  
11. [Considerações finais](#11-considerações-finais)

---

## 1. Resumo

Este trabalho implementa um sistema de controle de acesso por reconhecimento facial em que a decisão de liberar ou não a porta é tomada dentro de um microcontrolador, e não em um computador ou serviço na nuvem. O PC fica responsável apenas por capturar a imagem, localizar o rosto e normalizar a iluminação. A partir daí, uma ESP32 extrai as características da imagem (MB-LBP), compara com um banco de rostos guardado na memória Flash e envia o resultado, por ESP-NOW, para uma segunda ESP32 que controla um servomotor e dois LEDs em uma maquete de porta.

O projeto uniu duas disciplinas: Processamento de Imagens (filtros, extração de características, classificação) e Sistemas de Tempo Real (tarefas em paralelo no FreeRTOS, comunicação sem fio, máquina de estados e tratamento de concorrência no atuador). O hardware é simples, e a maior parte do esforço foi dedicada ao processamento de imagens e otimização matemática, áreas em que abordagens iniciais falharam e precisaram ser refinadas ao longo do desenvolvimento. Como boa parte do que está documentado aqui veio de coisas que deram errado e precisaram de solução, o histórico de desenvolvimento ocupa um espaço grande neste documento.

## 2. Objetivos

- Reconhecer rostos de forma que o resultado seja repetível e razoavelmente estável diante de mudanças de iluminação, sem depender de bibliotecas de IA prontas.  
- Executar a parte pesada do reconhecimento (extração de características e classificação) na ESP32.  
- Transmitir o resultado entre as placas sem depender de roteador Wi-Fi.  
- Acionar uma tranca física de forma previsível, sem tremores no servo e sem reinicializações por queda de tensão.  
- Otimizar o uso de CPU do computador e da FPU do microcontrolador para máxima fluidez.
- Manter um registro das tentativas de acesso.

## 3. Visão geral da arquitetura

O sistema tem três blocos:

```
 Câmera + PC (Python)            ESP32 Principal                  ESP32 Atuadora
 ---------------------           ------------------------         -------------------------
 Captura de vídeo                Recebe 64x64 via Serial          Recebe o pacote ESP-NOW
 Haar Cascade (em miniatura)-->  Imagem integral             -->  Debounce (3 confirmações da mesma pessoa)
 Recorte + resize 64x64          MB-LBP + histograma 5x5          Servo (GPIO 18)
 Tan & Triggs global             Qui-Quadrado Ponderado           LEDs verde/vermelho
 HUD, PiP e log em CSV           Amostra Mais Próxima (KNN)       Cooldown e tempo de porta aberta
(USB / Serial 460800 baud)       (Tudo operando em FLOAT)         (ESP-NOW, MAC a MAC)
```

1. **PC (Python).** Atua como o "olho" do sistema. Captura o vídeo, localiza o rosto com Haar Cascade (em uma imagem reduzida para poupar CPU), recorta na resolução original, redimensiona para 64x64, aplica o filtro de Tan & Triggs e envia os 4096 bytes da imagem pela porta Serial em alta velocidade (460800 baud). Também desenha a interface (HUD sincronizada) e grava o log de acessos.  
2. **ESP32 Principal (C++).** Recebe a imagem, calcula o MB-LBP e o histograma normalizado de padrões uniformes, compara com cada foto do banco guardado em `banco_rostos.h` usando a distância Qui-Quadrado Ponderada e envia o veredito (um `bool`) por ESP-NOW. Toda a matemática opera em precisão simples (`float`) para usar a FPU de hardware.
3. **ESP32 Atuadora (C++).** Fica na maquete da porta. Recebe os pacotes, decide quando abrir e fechar a tranca e controla os LEDs através de uma Máquina de Estados não-bloqueante sincronizada visualmente com o Python.

## 4. Fundamentação teórica

### 4.1 Processamento de Imagens e Extração

**Normalização de iluminação (Tan & Triggs).** A iluminação é o principal inimigo do reconhecimento facial. O pré-processamento de Tan & Triggs tem três etapas: correção gama (γ = 0,2), diferença de gaussianas (DoG, com σ = 1,0 e σ = 2,0) e equalização de contraste local com CLAHE (`clipLimit = 2.0`, grade 8x8).

**MB-LBP Padrões Uniformes.** O LBP clássico gera 256 padrões (muitos deles, apenas ruído). Adotamos o conceito de Padrões Uniformes (no máximo duas transições de 0 para 1), reduzindo a extração de 256 para apenas **59 padrões essenciais** (bordas e quinas úteis). O vetor final caiu de 6400 posições para apenas 1475.

**Imagem integral.** Para calcular as somas de bloco do MB-LBP sem percorrer todos os pixels repetidamente, constrói-se uma imagem integral. A soma de qualquer retângulo sai com apenas quatro acessos à memória.

**Histogramas por região e Normalização L1.** A imagem de códigos LBP é dividida em uma grade 5x5. Cada histograma sofre **Normalização L1** (seus valores são divididos pela soma da região), estabilizando as medições matemáticas.

### 4.2 Arquitetura de Hardware e Otimização

**FPU (Hardware de Ponto Flutuante).** O processador Xtensa LX6 da ESP32 possui hardware dedicado para precisão simples (`float` de 32 bits), mas emula precisão dupla (`double` de 64 bits) via software, o que é extremamente lento. Todo o banco de dados e algoritmos de cálculo foram reescritos de `double` para `float`, gerando um salto expressivo no tempo de classificação.

**Paralelismo com FreeRTOS.** A ESP32 Principal usa os dois núcleos. No Core 0 roda a leitura Serial (`receiveSerialTask`). No Core 1 roda a tarefa de processamento (`processImageTask`), bloqueada até ser notificada (`ulTaskNotifyTake`) da chegada de um frame. 

**Máquina de estados não-bloqueante na atuadora.** O acionamento mecânico foi arquitetado como uma FSM (*Finite State Machine*). O `loop()` monitora flags assincronamente usando `millis()`, garantindo que o servo não exija `delay()`, o que faria o rádio Wi-Fi perder pacotes cruciais.

## 5. Desenvolvimento: linha do tempo do projeto

O sistema não saiu pronto. O projeto evoluiu em sete fases, cada uma motivada por um gargalo matemático, físico ou de software da etapa anterior.

### Fase 1: Detecção de bordas com Sobel
A primeira ideia foi capturar o rosto no PC, aplicar a convolução de Sobel, e enviar a matriz 64x64 para a ESP32 comparar pixel a pixel. 
**Resultado:** O mapa de bordas mudava com qualquer alteração de luz ou rotação, gerando falsos positivos e negativos incontroláveis.

### Fase 2: Tan & Triggs e MB-LBP com Centroides
Mudamos de comparação de pixels para características de textura (MB-LBP). A ESP32 passou a classificar por Distância Euclidiana baseada em **Centroides** (a média de todas as fotos cadastradas de uma pessoa). 
**Resultado:** Melhorou, mas as distâncias saltavam entre 80 e 130 e geravam confusões.

### Fase 3: Unificação do fluxo de cadastro
Para evitar o uso de scripts espalhados, criei o `cadastrar_pessoa.py`, com interface visual e exportação direta do `.h` formatado para o projeto da ESP32.

### Fase 4: Desafios de integração hardware-software (Jitter e Brownout)
Ao integrar a tranca, surgiram problemas físicos graves:
1. **Jitter mecânico por EMI:** O pino de sinal do servo captava ruído das rajadas de RF do ESP-NOW. **Solução:** Aterramento Lógico. Após desligar o PWM (`detach()`), o pino é forçado em estado `LOW`.  
2. **Brownout:** O arranque do servo derrubava a tensão, reiniciando a placa. **Solução:** Alimentação do servo direto pelo VIN (5V) e adição de **3 capacitores eletrolíticos de 100 µF** em paralelo para suprir o tranco mecânico.

### Fase 5: Sincronia entre tela e porta (Condições de corrida)
O PC mostrava "Autorizado" enquanto o servo ainda estava se movendo, ou a câmera continuava enviando comandos de liberação durante o fechamento mecânico.
**Solução:** Implementação de tempos espelhados de Máquina de Estados no PC e na ESP32 (`TEMPO_MOVIMENTO_SERVO`, `TEMPO_PERMANENCIA` e `TEMPO_COOLDOWN`). O PC passou a exibir as tags de acordo com a fase mecânica (ex: `TRANCANDO (ESP SURDA)`).

### Fase 6: Precisão Cirúrgica — O fim do "Efeito Sopa"
Descobrimos, durante testes reais, que alguns usuários (como Gustavo e Kauan) nunca eram reconhecidos como si mesmos, mas o sistema os deixava entrar acusando falsamente que eram outras alunas. O script `avaliar_limiar.py` diagnosticou o **"Efeito Sopa"**: a média (centroide) das 37 fotos de um usuário formava um borrão matemático genérico que servia de "ímã" para invasores.
**Solução:** 
- Fim dos Centroides: Adotamos a **Amostra Mais Próxima (Nearest Neighbor)**. A ESP32 avalia as fotos individualmente.
- Compressão para 59 **Padrões Uniformes**, viabilizando guardar os vetores individuais sem estourar a memória.
- Troca da Distância Euclidiana para **Qui-Quadrado Ponderado**. A ESP32 dobra o peso dos olhos (x2.0) e minimiza o queixo/barba (x0.2). O limiar ideal caiu para `9.1`.

### Fase 7: Otimização Extrema (Versão Final)
O reconhecimento estava preciso, mas o FPS da câmera sofria e a resposta física da maquete parecia ter *lag*. Identificamos e corrigimos quatro gargalos:
1. **Gargalo da Porta Serial:** Enviar 4096 bytes a 115200 baud demorava ~350ms. Subimos o baud rate para **460800**, acelerando a via expressa de dados em 4x.
2. **Gargalo de CPU (Python):** O Haar Cascade exigia muito do PC. Passamos a buscar rostos numa imagem reduzida pela metade (`fator_escala = 0.5`) e reutilizar o objeto global do filtro CLAHE.
3. **Gargalo de FPU (ESP32):** A função matemática usava `double`. Convertemos o banco de rostos e todas as variáveis para `float`, ativando o coprocessador de hardware nativo da placa e eliminando divisões repetitivas em laço.
4. **Vetorização com NumPy:** O script de cadastro levava muito tempo para calcular o MB-LBP. Substituímos os laços `for` por fatiamento de matrizes (NumPy), acelerando o cadastro para milissegundos.

## 6. Hardware e esquema elétrico

### 6.1 ESP32 Principal (processamento)
Conectada ao PC por USB, usada para a comunicação Serial (460800 baud). Sem fiação externa.

### 6.2 ESP32 Secundária (atuador)
O servomotor e a estabilização elétrica são montados no barramento da protoboard.

| Componente | Pino da ESP32 (GPIO) | Conexão |
| :---- | :---- | :---- |
| Servomotor (sinal) | 18 | Fio de sinal (amarelo/laranja) |
| LED verde | 19 | Perna longa (+), com resistor |
| LED vermelho | 21 | Perna longa (+), com resistor |
| GND comum | GND | Fio do servo, perna (-) dos LEDs e perna curta (-) dos capacitores |
| Alimentação do servo | VIN / 5V | Fio vermelho do servo e perna longa (+) dos capacitores |
| Banco de Filtro | Paralelo 5V/GND | 3x Capacitores eletrolíticos de 100 µF |

### 6.3 Consumo de memória do banco
Para comportar os vetores expandidos da *Amostra Mais Próxima*, o firmware principal deve obrigatoriamente ser gravado com o esquema de partição **Huge APP**.

## 7. Estrutura do repositório

| Arquivo | Função | Situação |
| :---- | :---- | :---- |
| `esp-main.ino` | Firmware ESP32 Principal (Cálculo em Float, Baud 460800, Chi-2) | Atual |
| `esp-secundaria.ino` | Firmware ESP32 Atuadora (FSM, aterramento lógico, PWM) | Atual |
| `cam.py` | OpenCV em miniatura, HUD PiP unificado, recuperação Serial | Atual |
| `cadastrar_pessoa.py` | Captura PiP, extração LBP vetorizada (NumPy), banco em float | Atual |
| `avaliar_limiar.py` | Avaliação estática de precisão EER (FAR vs FRR) | Atual |

*(Scripts legados foram mantidos intencionalmente no histórico de commits para documentar a evolução do projeto).*

## 8. Como reproduzir o projeto

### 8.1 Pré-requisitos

- Arduino IDE com suporte a placas ESP32 e biblioteca `ESP32Servo`.  
- Python 3.10+ com bibliotecas: `pip install opencv-python pyserial numpy pandas`

### 8.2 Gravando as placas

1. Grave o `esp-secundaria.ino` na placa atuadora.  
2. Anote o MAC Address da atuadora e atualize a variável `macESP2` no `esp-main.ino`.  
3. Grave o `esp-main.ino` na placa principal utilizando Tools > Partition Scheme > **Huge APP**. (Certifique-se de fechar o Monitor Serial após isso).

### 8.3 Ajustes Operacionais (Windows vs Linux)

Ao abrir os arquivos `cam.py` e `cadastrar_pessoa.py`, ajuste dois detalhes cruciais dependendo do seu sistema operacional:

**Se usar Windows:**
- Ajuste a variável serial: `SERIAL_PORT = 'COM7'` (ou a COM correta).
- A captura de vídeo exige `cv2.CAP_DSHOW` para evitar lentidão ao iniciar a câmera:
  ```python
  cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
  ```

**Se usar Linux (Ubuntu / Mint):**
- Ajuste a porta: `SERIAL_PORT = '/dev/ttyUSB0'` (Lembre de dar permissão: `sudo chmod a+rw /dev/ttyUSB0`).
- Remova a flag do DSHOW, deixando a captura padrão:
  ```python
  cap = cv2.VideoCapture(0)
  ```

### 8.4 Cadastrando e Executando

- Para cadastrar usuários: `python3 cadastrar_pessoa.py`. Após cadastrar, **regrave o `esp-main.ino`** para embarcar o novo `banco_rostos.h`.
- Para monitorar o acesso em tempo real: `python3 cam.py`.

## 9. Auditoria de acessos

Tentativas são registradas em `relatorio_acessos.csv`. Para mitigar o "roubo de identidade" momentâneo de invasores sendo aceitos devido a picos anômalos de frames, o sistema possui lógica estrita no Python que exige **3 confirmações consecutivas do mesmo nome de usuário** para autorizar o envio físico do comando.

## 10. Limitações conhecidas e trabalhos futuros

- **Sem alinhamento de olhos:** Rotações pesadas do rosto distorcem a pontuação do Qui-Quadrado. Adicionar um classificador para olhos mitigaria isso.  
- **Vivacidade (Spoofing):** Não distingue um rosto real de uma foto em celular.  
- **Tracking Constante:** Detectamos no OpenCV frame a frame. O uso de um Tracker (ex: KCF) aliviaria a CPU, embora traga riscos ao alinhamento preciso do MB-LBP.
- **Armazenamento:** Cada cadastro exige flash da placa. Transferir o `.h` para o LittleFS eliminaria a necessidade de recompilar.

## 11. Considerações finais

A parte mais difícil do projeto foi o processamento de imagens e otimização matemática. O hardware é simples (uma ESP via cabo e outra com servo/LEDs), onde resolvi problemas de brownout rapidamente. Já o reconhecimento facial exigiu refatoração pesada. 

A principal lição é que o ajuste fino de algoritmos (como largar os Centroides genéricos pela Amostra Mais Próxima, ou comprimir os histogramas para usar a FPU da ESP32 de forma nativa) e o rastreamento dos gargalos (como saltar o Baud Rate para 460800) impactam a fluidez exponencialmente mais do que tentar corrigir tudo trocando placas ou aumentando a resolução de câmeras. O projeto deixou de ser uma prova de software conceitual para se consolidar como um sistema biometrial robusto de tempo real.
