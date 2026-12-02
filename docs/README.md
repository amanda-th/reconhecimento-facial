# Controle de Acesso: Sistema Híbrido de Reconhecimento Facial

<p align="center">
  <img src="https://img.shields.io/badge/C-A8B9CC?style=flat-square&logo=c&logoColor=black" alt="C" />
  <img src="https://img.shields.io/badge/C++-00599C?style=flat-square&logo=cplusplus&logoColor=white" alt="C++" />
  <img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/OpenCV-5C3EE8?style=flat-square&logo=opencv&logoColor=white" alt="OpenCV" />
  <img src="https://img.shields.io/badge/Hardware-ESP32-E7352C?style=flat-square&logo=espressif&logoColor=white" alt="ESP32" />
</p>

Projeto desenvolvido para as disciplinas de Processamento de Imagens e Sistemas de Tempo Real (UERGS).

**Linguagens:** C/C++ (firmware das duas ESP32, via Arduino IDE) e Python (captura, pré-processamento e geração do banco de rostos).
 
---

## Sumário

1. [Resumo](#1-resumo)
2. [Objetivos](#2-objetivos)
3. [Visão geral da arquitetura](#3-visão-geral-da-arquitetura)
4. [Fundamentação teórica](#4-fundamentação-teórica)
5. [Desenvolvimento: linha do tempo do projeto](#5-desenvolvimento-linha-do-tempo-do-projeto)
6. [Configuração final do sistema](#6-configuração-final-do-sistema)
7. [Hardware e esquema elétrico](#7-hardware-e-esquema-elétrico)
8. [Estrutura do repositório](#8-estrutura-do-repositório)
9. [Como reproduzir o projeto](#9-como-reproduzir-o-projeto)
10. [Auditoria de acessos e escolha do limiar](#10-auditoria-de-acessos-e-escolha-do-limiar)
11. [Material de apoio: slides e animação](#11-material-de-apoio-slides-e-animação)
12. [Limitações conhecidas e trabalhos futuros](#12-limitações-conhecidas-e-trabalhos-futuros)
13. [Q&A](#13-qa)
14. [Considerações finais](#14-considerações-finais)
15. [Glossário](#15-glossário)

---

## 1. Resumo

Este trabalho implementa um sistema de controle de acesso por reconhecimento facial em que a decisão de liberar ou não a porta é tomada dentro de um microcontrolador, e não em um computador ou serviço na nuvem. O PC fica responsável apenas por capturar a imagem, localizar o rosto e normalizar a iluminação. A partir daí, uma ESP32 extrai as características da imagem (MB-LBP), compara com um banco de rostos guardado na memória Flash e envia o resultado, por ESP-NOW, para uma segunda ESP32 que controla um servomotor e dois LEDs em uma maquete de porta.

O projeto uniu duas disciplinas: Processamento de Imagens (filtros, extração de características, classificação) e Sistemas de Tempo Real (tarefas em paralelo no FreeRTOS, comunicação sem fio, máquina de estados e tratamento de concorrência no atuador). O hardware é simples, e a maior parte do esforço foi dedicada ao processamento de imagens e à otimização matemática, áreas em que as abordagens iniciais falharam e precisaram ser refinadas ao longo do desenvolvimento.

<p align="center">
  <a href="https://www.linkedin.com/feed/update/urn:li:ugcPost:7532852251506331648">Vídeo: Demonstração do Controle de Acesso</a>
</p>

Como boa parte do que está documentado aqui nasceu de coisas que deram errado e precisaram de solução, **o histórico de desenvolvimento (seção 5) é o coração deste documento**: cada fase conta qual era o problema, como ele foi diagnosticado, o que foi feito e o que se aprendeu.

**O sistema hoje, em números:**

| Item | Valor |
| :---- | :---- |
| Imagem enviada à ESP32 | 64x64 pixels (4096 bytes) |
| Vetor de características por foto | 1475 números (25 regiões x 59 padrões) |
| Distância de comparação | Qui-Quadrado ponderado, vizinho mais próximo |
| Limiar de decisão | 10,36 (ponto de EER da configuração final) |
| Banco de rostos | 5 pessoas, 60 amostras |
| Velocidade da Serial | 460800 baud |
| Confirmações seguidas para abrir a porta | 3 |

## 2. Objetivos

- Reconhecer rostos de forma repetível e razoavelmente estável diante de mudanças de iluminação, sem depender de bibliotecas de IA prontas.
- Executar a parte pesada do reconhecimento (extração de características e classificação) na ESP32.
- Transmitir o resultado entre as placas sem depender de roteador Wi-Fi.
- Acionar uma tranca física de forma previsível, sem tremores no servo e sem reinicializações por queda de tensão.
- Otimizar o uso de CPU do computador e da FPU do microcontrolador para máxima fluidez.
- Manter um registro das tentativas de acesso.
- Escolher o limiar de decisão com base em medições (FAR, FRR e EER), e não por tentativa e erro.

## 3. Visão geral da arquitetura

O sistema tem três blocos:

```
 Câmera + PC (Python)            ESP32 Principal                  ESP32 Atuadora
 ---------------------           ------------------------         -------------------------
 Captura de vídeo                Recebe 64x64 via Serial          Recebe o pacote ESP-NOW
 Haar Cascade (em miniatura)-->  Imagem integral             -->  Debounce (3 confirmações seguidas)
 Recorte + resize 64x64          MB-LBP + histograma 5x5          Máquina de estados da porta
 Tan & Triggs                    Padrões uniformes (59)           Servo (GPIO 18)
 HUD, PiP e log em CSV           Qui-Quadrado Ponderado           LEDs verde/vermelho
 (USB / Serial 460800 baud)      Amostra Mais Próxima (KNN)       Cooldown e tempo de porta aberta
                                 (Tudo operando em FLOAT)         (ESP-NOW, MAC a MAC)
```

1. **PC (Python).** Atua como o "olho" do sistema. Captura o vídeo, localiza o rosto com Haar Cascade (em uma imagem reduzida pela metade, para poupar CPU), recorta na resolução original, redimensiona para 64x64, aplica o filtro de Tan & Triggs e envia os 4096 bytes da imagem pela Serial (460800 baud). Também desenha a interface (HUD, com uma miniatura "Visão ESP32") e grava o log de acessos. **O PC não decide nada**: ele só mostra o que a ESP32 respondeu.
2. **ESP32 Principal (C++).** Recebe a imagem, calcula o MB-LBP e o histograma normalizado de padrões uniformes, compara com **cada foto** do banco guardado em `banco_rostos.h` usando a distância Qui-Quadrado Ponderada e envia o veredito (um `bool`) por ESP-NOW. Toda a matemática opera em `float` para usar a FPU de hardware.
3. **ESP32 Atuadora (C++).** Fica na maquete da porta. Recebe os pacotes, decide quando abrir e fechar a tranca e controla os LEDs por uma Máquina de Estados não-bloqueante.

### 3.1 O caminho de uma tentativa de acesso, passo a passo

Para quem está vendo o sistema pela primeira vez, este é o "filme" completo de uma pessoa chegando à porta:

| # | Onde | O que acontece |
| :-: | :---- | :---- |
| 1 | PC | A webcam captura um quadro 640x480 e converte para cinza. |
| 2 | PC | O Haar Cascade acha o maior rosto (numa versão 320x240 do quadro, para ser mais rápido). |
| 3 | PC | O rosto é recortado do quadro original, encolhido para 64x64 e passa pelo filtro Tan & Triggs. |
| 4 | PC → ESP | O PC envia o caractere `S` e os 4096 bytes pela Serial. |
| 5 | ESP principal (Core 0) | A tarefa de I/O junta os bytes e "toca a campainha" para o Core 1. |
| 6 | ESP principal (Core 1) | Imagem integral → MB-LBP → histogramas 5x5 → normalização L1. |
| 7 | ESP principal (Core 1) | Compara o vetor com cada uma das 60 amostras (Qui-Quadrado ponderado) e guarda a menor distância. |
| 8 | ESP principal | Se a menor distância for ≤ 10,36, o veredito é "reconhecido". Envia o `bool` por ESP-NOW e responde ao PC por texto. |
| 9 | ESP atuadora | A cada "reconhecido" soma 1 no contador; ao chegar em 3 seguidos, abre a porta. Um "negado" zera o contador. |
| 10 | ESP atuadora | A máquina de estados abre, mantém aberta por 5 s, fecha e entra em cooldown de 3 s. |
| 11 | PC | A tela mostra o nome, a distância e a fase da porta; o resultado é gravado no CSV. |

### 3.2 O papel da ESP32 principal

A ESP32 principal é o "cérebro" do sistema: é ela que decide quem é a pessoa. O núcleo 0 só lê a Serial e monta a imagem; o núcleo 1 dorme até ser avisado e então faz toda a visão computacional, compara o resultado com cada amostra do banco (guardado na Flash) e decide se a menor distância está abaixo do limiar. O veredito segue em dois caminhos: texto para o PC (nome e distância) e um `bool` por ESP-NOW para a ESP32 atuadora.

[![](https://mermaid.ink/img/pako:eNp9lM1u00AQx19lNAeUQmzW8UcSiw_RiC-ppKYJoiJboYl3m6xqe6Ndu6SUSr3yDnBBnLhyQOJI36RPguxQlEJgT7bG85_f_Mezp5hqITHGw0y_SedkShhvc8MLAIBkMOGYDKCVUu4uTrbuTM3teyqnmcwhCpZRAKnOYUwF3ICxUbOZ5XgAjnPvHcfL8w-jy_OPcAsC1o9gelJK2-S_GG23IYhYjzGYUiU4voO9_auStprODC3m8HCUTDg-HCV-BxZGFalaUMbx4OrD-ghlZFoqXawxXxMZsAnH4cX3NJMaGPz4BnvLMdkjaC2M0kYJEhK8rT9k67O3P-G4c_EFCKw0ijKQkOuiJCBYd6BpqWVlDmkdtX9qyUJsJvPWyLyaLDE6_Yuts4ntX203I6t1PReerhhVUcqZaYyr5wJJZ8Kx48KzbWdnO4FWevFVqJm2wIAg7G2qlnRWmf6Eo-_CY1NzhcswBi_ohnBMmTbSQmtno4-Jv8oOJhwDF55XynlekTAkNCx0IWTztISIAeXaloZWf4m4CXchl4U2IJQtLz4VqSJoec5wuLFMsCoTnnIUN-Hy_WfwWNuP4D7Hs__M49HOg9GTSYvjo4zsPIYpFal-bbQttXXnDckaGSxXPR9mmkrLcesax94-OC5wpGNlCVpVVk9zqEt1eDKmI7nFEdya0fsLAJwmEFwF1iCT8Nc-lXJZ6hgKnUuQa57U65MMdl-Mr6_qmke_JaZaZ7DQpt4tZ7j7sk59MBj_XjMqKxLaEMcDbOPMKIFxaSrZxlyanOpXPK01OZZzmUuOMXA0UlRLR5A5clKdacORF2fYxgUVr7TOrySMrmZzjA8ps7IJYnyKS4w7XuR6HZ95rMv8buB7YRtPMA6Z2-8zFvYjFrJ-1-uetfFtI-e53TDs9fp-z2dBEIWh10YpVKnNs9VN1lxoZz8BoCVwMw?type=png)](https://mermaid.live/edit#pako:eNp9lM9u00AQxl9lNAeUQmz8n8SCIhq1gJQGt0lFRbZCE-82WdX2Rrt2SSmVuPIOcEGcuHJA4kjfpE-C7FCU0sCebI3nm99849lzTBUXGONxpt6kM9IljLaYZgUAQNIbM0x60Eopt-dnGw8n-v6mzGkqcoiCRRRAqnIYUQF3YKTldGoYHoFlbb5jePX-4_Dq_Se4B4HTjWByVgrT5B8Mt9oQRE7HcWBCFWf4DvYPr0uaajLVNJ_B9jAZM9weJr4Hcy2LVM4pY3h0_WF9uNQiLaUqVphviPScMcPB5Y80Ewoc-Pkd9hcjMifQmmuptOTEBbgbf8nWZ_9wzLB_-RUIjNCSMhCQq6IkIFh1oGmpZUQOaR01f2uJgq8nc1fI3Jos0Sq9xeatY_tX283Ial3XhudLRlmUYqob4-q5QOKNGXo27G5Z_a0EWunlNy6nyoADBGFnXbXEW2b6Y4a-DU91zRUuwhjc4EEIp5QpLQy0-mt9TPxldjBmGNiwV0lrryKuiSuYq4KL5mkBkQOUK1NqWv4l_C48glwUSgOXprz8XKSSoOVag8HaMsGyTHjOkN-Fqw9fwHXafgSPGV78Zx47_SfDZ-MWw52MzCyGCRWpeq2VKZWxZw3JChkslj0fZ4pKw3DjBsf-IVg2MKRTaQhaVVZPc6BKeXw2ohOxwRDsmtG9BQBWEwiuAyuQSfh7n0qxKFUMhcoFiBVP6vVJei8ORjdXdcWjPxITpTKYK13vljV48bJOfdIb_VkzKiviShPDI2zjVEuOcakr0cZc6JzqVzyvNRmWM5ELhjEw1IJXC4uTPrFSlSnNkBUX2MY5Fa-Uyq8ltKqmM4yPKTOiCWJ8jguMvci3Xc_rdoPADTpdN2rjGcau07G7XceJ3MjzfT-M_Is2vm3kXPtBGHY6Xb_jO0EQhaHbRsFlqfTu8iZrLrSLX6bTcEU)

### 3.3 O ciclo da porta na ESP32 atuadora

A ESP32 atuadora é o "porteiro": ela não sabe quem é a pessoa, só recebe um `bool` e executa uma máquina de estados não-bloqueante (sem `delay()` longo, só `millis()` e flags). O callback do rádio apenas conta confirmações e levanta uma flag; quem move a porta é o `loop()`.

[![](https://mermaid.ink/img/pako:eNp9k91q20AQhV9lmCunSGZlWf7Zi4ISu7SQxEWEFlqVsNVO5aWSxqwkN43xO_kZ_GRFcu26ifDl7pz59sxZZoMJa0KJZaUqmhmVWpW760Fs4wIA4Oubb-C6b-EhCu9vwlkIEr4zV9Arya4ZKAex3zlwO5_BmmxO2ZKvjr2nngZwt_g0v58tHj-GUfgYXkcfIpDgg6WEiyUlRjOUlNZGcwkECXOm-VcBmsCHEpI6X1mj-YjuoDWPhNfz6KHxKJwJlEfx39tXLt7Nb96HjY3gn7ZL8GL-lg09U5jEKOCT1-65zxoLSpVmeCarQEHCRaVSyl91yf_S7Cgfoi85qxh6K1O033C7-Hx1IZ0TVNNF1YG9VgYUTMV-9yLDDsypcmbrUprd43Urz92I_Q4dTK3RKCtbk4M52Vw1R9w0kBirJeUUo4QYLen6ydXK_nQTztjGGBdbdHClii_M-RFhuU6XKH-orKS2iHKDTyh9T_TFWAyEJwYjz_OHYwd_oxwGfeF7_mQkgqmYBqNhsHXwueWJ_mQcOEjaVGzvDjvVrtb2D5hVAqc?type=png)](https://mermaid.live/edit#pako:eNp9k91u2kAQhV9lNFekstEaY372opITqFopCZUVNVLqKtp6J2ZV24PWNk2CeCeegSerDIXSxOLSO-d8PnNWu8KENaHEslIVTYxKrcrdZS-2cQEA8P3DD3Ddj3AXhbdX4SQECT-ZK-iUZJcMlIPYbhy4nk5gSTanbM4XB-_R0wBuZt-mt5PZ49cwCh_Dy-hLBBJ8sJRwMafEaIaS0tpoLoEgYc40_y5AE_hQQlLnC2s0H9AttOYn4eU0umsyCmcE5UH89_Rdik_Tq89hEyP4p20TvNl_x4aOKUxiFPAxa_veJ8aCUqUZXskqUJBwUamU8ncu-V-bLeN99SVnFUNnYYrdNVzP7i_OtHOEajqr2rOXyoCCsdhu3nTYgjlOTmKda7N9vXblaRqx3aCDqTUaZWVrcjAnm6vmE1cNJMZqTjnFKCFGS7p-drWyv9yEM7YxxsUaHVyo4oE5PyAs1-kc5ZPKStoNUa7wGaXvia4Yip7wRG_geX5_6OALyn7QFb7njwYiGItxMOgHawdfdzzRHQ0DB0mbiu3N_k0lXDyZFNd_AJ9_A4I)

| Estado | LEDs | Servo | Sai quando |
| :---- | :---- | :---- | :---- |
| `TRANCADA` | Vermelho aceso | Solto (pino em LOW) | 3 "reconhecido" seguidos, com cooldown cumprido |
| `MOVENDO_PARA_ABRIR` | Verde aceso | Vai a 90° (PWM ligado) | Passam 0,8 s |
| `ABERTA` | Verde aceso | Solto (pino em LOW) | Passam 5 s |
| `MOVENDO_PARA_FECHAR` | Vermelho aceso | Vai a 0° (PWM ligado) | Passam 0,8 s (então inicia o cooldown de 3 s) |

Regras importantes: fora de `TRANCADA`, os pacotes de rádio são ignorados; em `TRANCADA`, só valem depois de 3 s do último fechamento (cooldown), e um "negado" zera a contagem de confirmações.

## 4. Fundamentação teórica

### 4.1 Processamento de Imagens e extração de características

**Imagem é uma tabela de números.** Cada pixel em tons de cinza guarda um valor de 0 a 255 (o brilho). O computador nunca "vê" um rosto: ele compara tabelas. Por isso usamos cinza (1 número por pixel, em vez de 3 da imagem colorida) e encolhemos o rosto para 64x64 (4096 pixels, cerca de 75 vezes menos que a imagem da câmera): menos números significam menos contas, o que importa num chip pequeno.

**Normalização de iluminação (Tan & Triggs).** A iluminação é o principal inimigo do reconhecimento facial: se a luz muda, todos os números mudam. O pré-processamento de Tan & Triggs tem três etapas:

1. **Correção gama (γ = 0,2):** comprime a diferença entre luz e sombra.
2. **Diferença de gaussianas (DoG, σ = 1,0 menos σ = 2,0):** subtrai a "luz geral da sala" (baixas frequências) e preserva contornos e textura da pele (altas frequências).
3. **CLAHE (`clipLimit = 2.0`, grade 8x8):** equaliza o contraste em blocos pequenos, destacando microtexturas sem amplificar ruído.

**MB-LBP (Multi-Block Local Binary Patterns).** Em vez de comparar pixels soltos, comparamos **blocos de 3x3 pixels**. Para cada posição, o bloco central é comparado com seus 8 blocos vizinhos (região de 9x9 pixels): vizinho maior ou igual ao centro vale 1, menor vale 0. Os 8 bits formam um código de 0 a 255 que descreve a "textura" local (borda, quina, área plana). Essa descrição é muito mais estável à luz do que o valor bruto do pixel.

**Padrões Uniformes.** O LBP clássico gera 256 códigos possíveis, e muitos são só ruído. Um padrão é *uniforme* se, percorrendo os 8 bits em círculo, ele tem no máximo duas transições entre 0 e 1. Existem 58 desses (os que representam bordas, quinas e áreas planas); todos os demais caem em um 59º "balde de ruído". Resultado: 256 → **59 padrões**.

**Imagem integral.** Para somar um bloco 3x3 sem percorrer 9 pixels toda vez, constrói-se uma imagem onde cada ponto guarda a soma de tudo que está acima e à esquerda dele. A soma de **qualquer** retângulo sai com apenas quatro leituras de memória, em tempo constante.

**Histogramas por região e normalização L1.** A imagem de códigos é dividida numa grade 5x5 (25 regiões) e cada região gera um histograma de 59 posições. Cada histograma é dividido pela sua soma (**normalização L1**), para que regiões de bordas maiores (16 pixels em vez de 12) não pesem mais que as demais. Vetor final: 25 x 59 = **1475 números**.

**Distância Qui-Quadrado (Chi-Square).** Compara dois histogramas com a fórmula `(a - b)² / (a + b)`. Diferente da Euclidiana, ela **relativiza** o erro: uma diferença pequena num padrão raro (como o canto de um olho) pesa tanto quanto uma diferença grande num padrão comum. Padrões raros carregam muita identidade.

**Pesos regionais (Weighted LBP).** Nem todas as regiões do rosto são igualmente confiáveis. Olhos e nariz são "biometria rígida"; o queixo sofre com barba e sombra. A distância é multiplicada por um peso por região:

```
0.5  1.0  1.0  1.0  0.5     <- testa e fundo
0.5  2.0  2.0  2.0  0.5     <- olhos e sobrancelhas
0.5  2.0  2.0  2.0  0.5     <- nariz
0.5  1.5  1.5  1.5  0.5     <- boca (varia com expressão)
0.2  0.5  0.5  0.5  0.2     <- queixo e pescoço (muito ruído)
```

**Amostra Mais Próxima (Nearest Neighbor, 1-NN).** O visitante é comparado com **cada foto individual** do banco, e vale a menor distância encontrada. A foto vencedora diz quem a pessoa seria; se mesmo a melhor distância passar do limiar, o acesso é negado.

### 4.2 Arquitetura de hardware e otimização

**FPU (hardware de ponto flutuante).** O processador Xtensa LX6 da ESP32 tem hardware dedicado para `float` (32 bits), mas **emula `double` (64 bits) por software**, o que é muito mais lento. Todo o banco de dados e todas as contas do firmware usam `float` (por isso os números do `.h` terminam em `f`, como `0.031250f`).

**Paralelismo com FreeRTOS.** A ESP32 principal usa os dois núcleos:
- **Core 0:** `receiveSerialTask` só lê a porta Serial (I/O). Não faz conta nenhuma.
- **Core 1:** `processImageTask` fica *dormindo* (sem gastar CPU) até ser acordada por `ulTaskNotifyTake` e então dedica todo o clock à visão computacional.
- O `loop()` do Arduino é apagado (`vTaskDelete`): o FreeRTOS governa tudo.

**Máquina de estados não-bloqueante (FSM) na atuadora.** O acionamento mecânico usa quatro estados (`TRANCADA`, `MOVENDO_PARA_ABRIR`, `ABERTA`, `MOVENDO_PARA_FECHAR`). O `loop()` consulta o `millis()` e flags, **sem nunca usar `delay()` longo**: um `delay` deixaria a placa surda ao rádio e ela perderia pacotes.

**Comunicação ESP-NOW.** Protocolo de rádio da Espressif que liga as placas pelo endereço MAC, sem roteador nem internet. O pacote é minúsculo: um único `bool`.

## 5. Desenvolvimento: linha do tempo do projeto

O sistema não saiu pronto. Ele evoluiu em **sete fases**, cada uma motivada por um gargalo matemático, físico ou de software da etapa anterior. Em cada fase, abaixo, aparecem: a ideia, o que deu errado, o diagnóstico e a solução.

### Visão geral em uma tabela

| Fase | Tema | Problema que forçou a mudança | Solução |
| :-: | :---- | :---- | :---- |
| 1 | Bordas (Sobel) | Muito sensível a luz e ângulo | Abandonar a comparação direta de pixels |
| 2 | Tan & Triggs + MB-LBP + Centroides | "Efeito Sopa": falsos positivos, distâncias 80 a 130 | (resolvido na fase 6) |
| 3 | Cadastro unificado | Scripts soltos e confusos | `cadastrar_pessoa.py` com interface e exportação do `.h` |
| 4 | Mundo físico | Tremor do servo (EMI) e reinicializações (brownout) | Aterramento lógico e capacitores |
| 5 | Tempo real | Tela e porta fora de sincronia; `delay()` deixa a placa surda | FreeRTOS, FSM não-bloqueante e debounce |
| 6 | Precisão | Efeito Sopa | 1-NN, 59 padrões uniformes, Qui-Quadrado e pesos regionais |
| 7 | Desempenho | FPS baixo e lag | Baud 460800, `float`, Haar em miniatura e NumPy |

### Fase 1: Detecção de bordas com Sobel (a abordagem ingênua)

- **A ideia:** capturar o rosto no PC, aplicar a convolução de Sobel para extrair as bordas, reduzir para 64x64 e enviar a matriz para a ESP32 comparar pixel a pixel.
- **O problema:** fracasso total. As bordas do Sobel dependem muito da iluminação direcional e do ângulo. Uma leve rotação do rosto ou uma mudança de luz alterava a matriz inteira, gerando falsos positivos e falsos negativos incontroláveis.
- **A lição:** era preciso abandonar a comparação direta de pixels e focar em **textura**. Esses scripts ficaram guardados em `arquivos-antigos/`.

### Fase 2: Tan & Triggs, MB-LBP e os "Centroides"

- **A ideia:** usar Tan & Triggs para remover a luz ambiente e o MB-LBP para extrair a textura. A classificação era por **Distância Euclidiana** contra um **Centroide**: a média matemática de todas as fotos de uma pessoa.
- **O problema (o "Efeito Sopa"):** muitos falsos positivos. Colegas homens (como Gustavo e Kauan) eram barrados ou, pior, identificados como alunas (como a Rafaela). A distância de reconhecimento era alta e instável (entre 80 e 130).
- **O diagnóstico:** o erro não era da câmera, era da matemática. Ao tirar a média de 37 fotos do Gustavo (com vários ângulos e luzes), o centroide virava um borrão genérico, uma "sopa". Qualquer visitante ficava matematicamente próximo dessa sopa. (A explicação completa está na [Fase 6](#fase-6-precisão-cirúrgica-o-fim-do-efeito-sopa).)

### Fase 3: Unificação do cadastro e interface

- **O problema:** os scripts de captura e de geração do banco eram separados e confusos.
- **A solução:** o script unificado `cadastrar_pessoa.py`, que:
  - pede o nome da pessoa e abre a câmera, com uma janela *Picture-in-Picture* que mostra em tempo real como o filtro "enxerga" o rosto;
  - salva, a cada tecla `c`, a imagem processada (PNG, sem perdas) e um recorte bruto com margem de 25% (em `rostos_brutos/`);
  - ao terminar, calcula os vetores e **exporta o `banco_rostos.h` direto na pasta da ESP32**.
- Para fotos que já existiam, o `processar_banco_antigo.py` faz o mesmo processamento em lote (aqui sem pressa de FPS, o Haar usa `scaleFactor = 1.05`, mais minucioso que os 1.15 da câmera ao vivo). Os PNG evitam as perdas do JPEG, que o LBP, muito sensível aos vizinhos de cada pixel, sentiria.

### Fase 4: O mundo físico (jitter, brownout e EMI)

Ao ligar a ESP32 secundária (atuadora) à tranca, surgiram problemas elétricos severos:

1. **Jitter mecânico (interferência de RF).** Depois do `detach()` (que desliga o PWM para poupar energia), o pino do servo ficava flutuante e funcionava como uma antena. As rajadas de rádio do ESP-NOW induziam ruído e o motor tremia sozinho.
   - *Solução:* **aterramento lógico.** Após o `detach()`, o código força o pino como `OUTPUT` em `LOW` (0 V), matando a antena.
2. **Brownout (queda de tensão).** O tranco inicial do servo (*inrush current*) puxava tanta corrente que a tensão da placa caía e a ESP32 reiniciava.
   - *Solução:* alimentar o servo pelo pino **VIN (5 V)** e adicionar um banco de filtro em paralelo (3 capacitores eletrolíticos de 100 µF, 300 µF no total), que fornece o pico de corrente.

### Fase 5: Concorrência e tempo real (RTOS, FSM e debounce)

- **O problema:** a interface do PC mostrava "Autorizado" enquanto a porta ainda estava se movendo. Pior: se o firmware usasse `delay()` para manter a porta aberta, a placa ficava **surda ao rádio** e perdia pacotes.
- **A solução no atuador:** uma **Máquina de Estados não-bloqueante** com `millis()`, com os tempos `TEMPO_MOVIMENTO_SERVO` = 0,8 s, `TEMPO_PERMANENCIA` = 5 s e `TEMPO_COOLDOWN` = 3 s. O único `delay` longo fica no boot, para garantir o zero mecânico do servo.
- **A solução de segurança (debounce):** o atuador **não abre na primeira mensagem**. Ele exige 3 pacotes "reconhecido" seguidos; um único "negado" zera a contagem. O *cooldown* de 3 s após o fechamento evita condições de corrida mecânicas (chegar ordem de abertura enquanto a porta ainda está fechando).
- **A solução no firmware principal:** **FreeRTOS**. O Core 0 ficou dedicado à leitura Serial (I/O) e o Core 1 dorme até a imagem chegar, acordando só para a conta (visão computacional).
- **A solução no PC:** o `cam.py` espelha os mesmos tempos da máquina de estados e mostra a fase real da porta no HUD: `ANALISANDO (ABRINDO)...` → `AUTORIZADO` → `TRANCANDO (ESP COOLDOWN)`. A comunicação com a ESP roda numa *thread* separada, para o vídeo não congelar esperando a Serial.

> **Duas camadas de debounce.** O `cam.py` também conta 3 confirmações, mas **da mesma pessoa** (se o nome oscilar, zera). Isso afeta o HUD e o log. Quem de fato abre a porta é a contagem da ESP atuadora, que recebe um `bool` direto da ESP principal, sem passar pelo PC.

### Fase 6: Precisão cirúrgica (o fim do "Efeito Sopa")

A reescrita da arquitetura de classificação foi guiada pelo script de auditoria `avaliar_limiar.py`.

**O que causava o Efeito Sopa.** O centroide de 37 fotos com luzes, sombras e rotações diferentes não cria um "Super Gustavo": cria um borrão que perdeu a nitidez de qualquer foto real. Esse borrão fica no meio do espaço matemático e vira um **ímã de erros**. Na prática, quando o Gustavo real parava na porta, seu rosto nítido ficava mais distante da própria "sopa" do que da sopa de outra pessoa (a da Rafaela atraía 31,6% dos erros do sistema). As curvas de usuários legítimos e impostores se cruzavam: o sistema não reconhecia feições, só jogava o rosto na sopa mais próxima.

**As quatro correções:**

1. **Amostra Mais Próxima (Nearest Neighbor).** Fim dos centroides. O banco passou a guardar **cada foto separadamente**, e o visitante é testado contra todas. Se o Gustavo para na porta com sombra no lado esquerdo, a ESP encontra a foto que também tinha sombra no lado esquerdo e crava a identidade. Em vez de uma chance genérica, ele passa a ter várias chances reais de acerto.
2. **Padrões Uniformes (256 → 59).** Guardar dezenas de fotos individuais estouraria a memória, então o vetor encolheu de 6400 para **1475** números. Para as 60 fotos atuais: cerca de 346 KB em vez de cerca de 1,5 MB.
3. **Distância Qui-Quadrado.** Substituiu a Euclidiana (onde um único padrão muito frequente "engolia" os detalhes raros, como cantos dos olhos). As distâncias caíram para a faixa de 5 a 15.
4. **Pesos regionais.** O script mostrou que queixo e barba geravam ruído. Foi criada a matriz `PESOS_REGIAO` no C++: olhos e nariz valem **x2,0**, o queixo vale **x0,2**.

**Como cada correção ajudou** (taxa de erro igual, EER, no teste *leave-one-out* do `avaliar_limiar.py`; menor é melhor):

| Variante | Características | EER centroide | EER amostra | Limiar do EER (amostra) |
| :---- | :---- | :-: | :-: | :-: |
| A | 256 padrões, contagem, Euclidiana | 18,33% | 11,67% | 111,28 |
| B | 256 padrões, L1 por região, Qui-Quadrado | 13,33% | 8,33% | 17,76 |
| C | 59 padrões uniformes, L1, Qui-Quadrado | 16,67% | 10,00% | 9,26 |
| **F (final)** | **C + pesos regionais (Qui-Quadrado ponderado)** | 15,00% | **8,33%** | **10,36** |

**Leitura da tabela:**

- A amostra mais próxima vence o centroide nas quatro variantes (de 5,0 a 6,7 pontos percentuais).
- Passar de 256 para 59 padrões (B para C) piora o EER de 8,33% para 10,00%, mas encolhe o vetor 4,3 vezes (6400 para 1475 números). Os pesos regionais (F) recuperam os 8,33% com o vetor pequeno.
- Em relação à variante de partida (A, centroide, 18,33%), a configuração final reduz o EER em mais da metade.
- O limiar que iguala FAR e FRR na configuração final é **10,36**, valor usado no firmware. (As escalas dos limiares mudam de variante para variante, por isso só o da F importa para o sistema.)

![Curvas de avaliação do limiar](../data/curvas_limiar.png)

> O teste *leave-one-out* tira uma foto do banco, usa-a como visitante e compara com as outras. É um cenário **otimista** (as fotos são da mesma sessão); testar com fotos de outro dia (`--teste`) é o desafio real.

Paramos de comparar o visitante com a média das fotos, porque a média de vários ângulos não existe no mundo real. Passamos a procurar a foto isolada mais parecida com ele naquele exato segundo.

### Fase 7: Otimização

O reconhecimento estava preciso, mas o FPS era baixo e havia *lag*. Quatro gargalos foram atacados:

1. **Serial.** Enviar 4096 bytes a 115200 baud levava ~350 ms (a 8N1, cada byte ocupa 10 bits: 40960 bits ÷ 115200 ≈ 355 ms). Subindo para **460800** baud em ambos os lados, o envio caiu para ~89 ms, elevando o teto teórico para cerca de **11 FPS**.
2. **FPU.** A ESP emulava `double` por software. Todo o banco e toda a matemática do C++ foram convertidos para `float`, que roda direto na FPU de hardware.
3. **Python (Haar e OpenCV).** No `cam.py`, o Haar Cascade passou a buscar rostos numa imagem reduzida pela metade (`fator_escala = 0.5`); o objeto `CLAHE`, pesado, passou a ser criado uma única vez, globalmente; e o redimensionamento foi padronizado com `cv2.INTER_AREA`, que evita distorções de textura (efeito moiré).
4. **Vetorização com NumPy.** O cadastro demorava por causa de laços `for` em Python. A extração MB-LBP do `cadastrar_pessoa.py` foi reescrita com fatiamento de matrizes do NumPy, e a geração do banco ficou quase instantânea.

> **Detalhe que importa:** o *mesmo* pré-processamento precisa ser usado no cadastro e ao vivo (mesmo recorte, mesma interpolação `INTER_AREA`, mesmo Tan & Triggs, mesma tabela de padrões uniformes). Se a foto cadastrada e a foto ao vivo forem tratadas de forma diferente, a distância perde o sentido.

### Linha do tempo no Git

Os commits ajudam a situar as fases no calendário (as fases se sobrepõem, e as correções finais vieram em lotes):

| Marco no repositório | Fase |
| :---- | :-: |
| Primeiros commits: matriz de bordas, tentativa com o próprio rosto, troca do `.txt` por `.h`, criação do `esp-secundaria.ino` | 1 |
| "Troca de algoritmo de rec": saída do Sobel | 2 |
| Implementação do Viola-Jones (Haar Cascade) | 2 |
| Mudanças no algoritmo, na ESP secundária e no `cam.py` | 3, 5 |
| Mais imagens no banco; correção do *jittering* | 4 |
| Sincronização do status da câmera com o atuador; ajuste do limiar LBP | 5, 6 |
| HUD unificado no cadastro, MB-LBP otimizado, interpolação padronizada; organização do repositório e da página | 7 |

## 6. Configuração final do sistema

| Parâmetro | Valor | Onde está |
| :---- | :---- | :---- |
| Resolução da câmera | 640x480 | `cam.py` |
| Detecção Haar | `scaleFactor` 1.15, `minNeighbors` 5, imagem a 50% | `cam.py` |
| Imagem enviada à ESP | 64x64, cinza, Tan & Triggs | `cam.py` |
| Serial | 460800 baud | `cam.py` e `esp-main.ino` |
| Bloco MB-LBP / região | 3x3 pixels / 9x9 pixels | `esp-main.ino` |
| Grade de histogramas | 5x5 (25 regiões) | `esp-main.ino` |
| Bins por região | 59 (58 uniformes + 1 de ruído) | `esp-main.ino` |
| Tamanho do vetor | 1475 `float` | `esp-main.ino` |
| Distância | Qui-Quadrado ponderado | `esp-main.ino` |
| **Limiar** | **10,36** | `esp-main.ino` (`threshold`) |
| Tarefas FreeRTOS | `RxTask` (Core 0, prioridade 1), `ProcTask` (Core 1, prioridade 2) | `esp-main.ino` |
| Confirmações para abrir | 3 seguidas | `esp-secundaria.ino` |
| Movimento do servo / porta aberta / cooldown | 0,8 s / 5 s / 3 s | `esp-secundaria.ino` e `cam.py` |
| Banco atual | 5 pessoas, 60 amostras | `banco_rostos.h` |

## 7. Hardware e esquema elétrico

### 7.1 ESP32 Principal (processamento)

Conectada ao PC por USB, usada para a comunicação Serial (460800 baud). Sem fiação externa.

### 7.2 ESP32 Secundária (atuador)

O servomotor e a estabilização elétrica são montados na protoboard.

| Componente | Pino da ESP32 (GPIO) | Conexão |
| :---- | :---- | :---- |
| Servomotor (sinal) | 18 | Fio de sinal (amarelo/laranja) |
| LED verde | 19 | Perna longa (+), com resistor |
| LED vermelho | 21 | Perna longa (+), com resistor |
| GND comum | GND | Fio do servo, perna (-) dos LEDs e perna curta (-) dos capacitores |
| Alimentação do servo | VIN / 5V | Fio vermelho do servo e perna longa (+) dos capacitores |
| Banco de filtro | Paralelo 5V/GND | 3x capacitores eletrolíticos de 100 µF |

### 7.3 Consumo de memória do banco

Para comportar os vetores da *Amostra Mais Próxima*, o firmware principal deve ser gravado com o esquema de partição **Huge APP**. Cada amostra ocupa 1475 x 4 bytes = 5900 bytes; 60 amostras ocupam cerca de 346 KB de Flash.

## 8. Estrutura do repositório

```
reconhecimento-facial/
├── esp-code/
│   ├── esp-main/
│   │   ├── esp-main.ino            Firmware da ESP32 principal
│   │   └── banco_rostos.h          Banco de rostos (gerado pelo cadastro)
│   └── esp-secundaria/
│       └── esp-secundaria.ino      Firmware da ESP32 atuadora
├── python-scripts/
│   ├── cam.py                      Monitoramento ao vivo (câmera + HUD + log)
│   ├── cadastrar_pessoa.py         Cadastro com interface e geração do .h
│   ├── avaliar_limiar.py           Auditoria estatística (FAR, FRR, EER)
│   ├── processar_banco_antigo.py   Processamento em lote de fotos já existentes
│   └── haarcascade_frontalface_default.xml
├── data/
│   ├── relatorio_acessos.csv       Log de tentativas de acesso
│   └── curvas_limiar.png           Curvas da avaliação do limiar
├── docs/
│   ├── README.md                   Este documento
│   └── Reconhecimento_Facial_ESP32_Final.pdf   Slides da apresentação
├── arquivos-antigos/               Scripts das primeiras fases (Sobel, LBP com 256 bins)
├── index.html                      Animação interativa do projeto
└── (imagens/, imagens_processadas/, rostos_brutos/ ficam fora do Git: .gitignore)
```

| Arquivo | Função | Situação |
| :---- | :---- | :---- |
| `esp-main.ino` | Firmware principal: FreeRTOS, MB-LBP, Qui-Quadrado ponderado, 1-NN, `float`, 460800 baud | Atual |
| `esp-secundaria.ino` | Firmware do atuador: FSM, debounce, cooldown, aterramento lógico do servo | Atual |
| `cam.py` | Haar em miniatura, Tan & Triggs, HUD com PiP, thread de Serial, log | Atual |
| `cadastrar_pessoa.py` | Captura com PiP, MB-LBP vetorizado, exporta o banco em `float` | Atual |
| `avaliar_limiar.py` | Avaliação estática: centroide vs. amostra, FAR, FRR e EER | Atual |
| `processar_banco_antigo.py` | Converte fotos antigas para o formato do banco | Atual |
| `arquivos-antigos/` | Sobel (fase 1) e LBP com 256 bins e centroides (fase 2) | Histórico |

*As pastas de fotos (`imagens`, `imagens_processadas`, `rostos_brutos`) estão no `.gitignore` de propósito: são dados biométricos de pessoas e não devem ser publicados.*

## 9. Como reproduzir o projeto

### 9.1 Pré-requisitos

- Arduino IDE com suporte a placas ESP32 e a biblioteca `ESP32Servo`.
- Python 3.10+ com: `pip install opencv-python pyserial numpy matplotlib`
- O cadastro usa `tkinter` (já vem com o Python no Windows; no Linux: `sudo apt install python3-tk`).

### 9.2 Gravando as placas

1. Grave o `esp-secundaria.ino` na placa atuadora e descubra o MAC dela.
2. Atualize `macESP2` no `esp-main.ino` com o MAC da atuadora.
3. Grave o `esp-main.ino` na placa principal com *Tools > Partition Scheme > **Huge APP***. Feche o Monitor Serial depois (ele ocupa a porta que o `cam.py` precisa).

### 9.3 Ajustes por sistema operacional

Nos arquivos `cam.py` e `cadastrar_pessoa.py`, ajuste:

**Windows**
- `SERIAL_PORT = 'COM7'` (ou a COM correta).
- A captura usa `cv2.CAP_DSHOW`, que evita lentidão ao abrir a câmera:
  ```python
  cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
  ```

**Linux (Ubuntu / Mint)**
- `SERIAL_PORT = '/dev/ttyUSB0'` (dê permissão: `sudo chmod a+rw /dev/ttyUSB0`).
- Remova o `CAP_DSHOW`:
  ```python
  cap = cv2.VideoCapture(0)
  ```

### 9.3.1 Onde executar

Os scripts usam caminhos relativos. Execute-os de dentro da pasta `python-scripts/`: o cadastro grava o `banco_rostos.h` em `../esp-code/esp-main/`, e o `cam.py` grava o log em `../data/`.

### 9.4 Cadastrando e executando

1. **Cadastrar:** `python3 cadastrar_pessoa.py`. Digite o nome (sem espaços), pressione `c` para cada foto (varie ângulo e iluminação; umas 5 ou 6 por pessoa) e `q` para terminar.
2. **Regravar a ESP principal.** O banco vive dentro do firmware: depois de cadastrar, grave de novo o `esp-main.ino` para embarcar o novo `banco_rostos.h`.
3. **Monitorar:** `python3 cam.py` (tecla `q` para sair).
4. **Avaliar o limiar:** `python3 avaliar_limiar.py --pasta imagens_processadas`.

## 10. Auditoria de acessos e escolha do limiar

### 10.1 Log de acessos

Cada resultado aparece no HUD e é gravado em `data/relatorio_acessos.csv`, no formato `Data_Hora, Nome, Status, Distancia_LBP`, com no máximo uma linha a cada 3 segundos (anti-spam). O status é `LIBERADO` ou `BARRADO`.

O `cam.py` só marca `LIBERADO` depois de 3 respostas seguidas apontando para a **mesma pessoa**, o que evita que uma oscilação momentânea entre dois nomes apareça como liberação.

### 10.2 FAR, FRR e EER (a "gangorra" do limiar)

Todo limiar é um compromisso entre dois erros:

- **FAR** (*False Acceptance Rate*): impostores que entram. Cresce quando o limiar é frouxo (alto).
- **FRR** (*False Rejection Rate*): pessoas cadastradas barradas. Cresce quando o limiar é rígido (baixo).
- **EER** (*Equal Error Rate*): o ponto onde as duas curvas se cruzam. É o limiar "equilibrado".

O `avaliar_limiar.py` calcula essas curvas para cada variante do algoritmo e a **escolha do limiar sai de dados**, não de palpite. Para a configuração final (variante F, amostra mais próxima), o EER é de 8,33% e o limiar correspondente é **10,36**, que é o valor em uso no firmware. As distâncias observadas no log ficam em torno de 7,5 a 15,5, o que faz sentido para essa escala.

## 11. Material de apoio: slides e animação

Além deste README, o repositório traz dois materiais pensados para aula:

- **`docs/Reconhecimento_Facial_ESP32_Final.pdf`:** apresentação de 75 slides, em tom didático. Parte dos fundamentos (a imagem como tabela de números, tons de cinza, como achar o rosto) e segue as fases do projeto até o fechamento. Os slides agrupam a otimização final no bloco "Mundo físico".
- **`index.html`:** animação interativa chamada "Uma pessoa chega à porta". Ela segue um rosto saindo da webcam, passando pelo Python e pela ESP principal, até a ESP que abre a porta; mostra o contador de acertos seguidos (0/3), a máquina de estados da porta, as curvas de FAR/FRR/EER com o limiar e um mapa arquivo a arquivo do projeto. Abra o arquivo no navegador (ou pela página publicada do repositório). Os botões controlam a animação, que também roda sozinha.

## 12. Limitações conhecidas e trabalhos futuros

- **Sem alinhamento de olhos.** Rotações fortes do rosto distorcem a pontuação. Detectar os olhos e alinhar o rosto antes do recorte mitigaria isso. (O cadastro já guarda recortes brutos com margem e as caixas em `rostos_brutos/`, que podem servir de base.)
- **Sem prova de vivacidade (*spoofing*).** O sistema não distingue um rosto real de uma foto no celular.
- **Debounce do atuador não confere identidade.** A ESP atuadora recebe só um `bool`: três "reconhecido" seguidos abrem a porta mesmo que venham de pessoas diferentes. Enviar também o ID da pessoa no pacote ESP-NOW fecharia essa brecha.
- **Detecção quadro a quadro.** O Haar roda em todo frame. Um *tracker* (por exemplo KCF) aliviaria a CPU, com o risco de prejudicar o alinhamento preciso exigido pelo MB-LBP.
- **Banco dentro do firmware.** Cada cadastro exige regravar a placa. Mover o banco para o LittleFS eliminaria a recompilação.
- **Validação ainda otimista.** As curvas atuais usam *leave-one-out* nas fotos de uma mesma sessão. Uma avaliação com fotos de outros dias e de pessoas fora do banco (`--teste`) daria uma medida mais honesta.
- **Escala do banco.** O tempo de classificação cresce linearmente com o número de amostras (cada foto custa 1475 comparações por quadro).

## 13. Q&A

**Por que não comparar a imagem pixel a pixel?**
Porque a luz e o ângulo mudam todos os pixels. Foi exatamente o que deu errado na fase 1.

**O que é o "Efeito Sopa"?**
É o que acontece ao representar uma pessoa pela média de várias fotos (o centroide): a média borra os detalhes e vira um rosto genérico, que atrai visitantes parecidos com "qualquer um". A cura foi guardar e comparar cada foto separadamente.

**Por que Qui-Quadrado e não Euclidiana?**
A Euclidiana deixa os padrões muito frequentes dominarem o resultado. O Qui-Quadrado divide a diferença pela soma, e assim padrões raros (como cantos dos olhos), que carregam muita identidade, passam a pesar corretamente.

**Por que reduzir de 256 para 59 padrões?**
Para caber na memória (vetor de 6400 para 1475 números) e para descartar códigos que são só ruído, ficando com as bordas e quinas úteis.

**Por que `float` e não `double`?**
A ESP32 tem FPU só para 32 bits. `double` é emulado por software, muito mais lento.

**Por que dois núcleos?**
Para a leitura da Serial (I/O) nunca disputar tempo com a matemática. O Core 1 dorme até a imagem chegar e só então trabalha.

**Por que a atuadora não usa `delay()`?**
Porque `delay()` deixaria a placa surda ao rádio. Com a máquina de estados e o `millis()`, o `loop` roda milhares de vezes por segundo e continua ouvindo o ESP-NOW.

**Por que o pino do servo era forçado em LOW?**
Sem o PWM, o pino flutuante age como antena e capta o ruído do rádio, fazendo o servo tremer. Aterrar o pino (0 V) elimina essa antena.

**Por que o Haar usa `scaleFactor` 1.15 na câmera e 1.05 no processamento em lote?**
Ao vivo, o FPS importa e a varredura em saltos de 15% é mais leve. Em lote, não há pressa, então vale a varredura minuciosa de 5% em 5%.

**Por que a Serial a 460800 baud?**
Para enviar 4096 bytes em ~89 ms em vez de ~355 ms.

**Como o limiar foi escolhido?**
Pelo EER, no `avaliar_limiar.py`: o ponto em que a taxa de impostores aceitos é igual à de pessoas cadastradas barradas. Para a configuração final, esse ponto é 10,36.

## 14. Considerações finais

A parte mais difícil do projeto foi o processamento de imagens e a otimização matemática. O hardware é simples (uma ESP via cabo e outra com servo e LEDs), e os problemas elétricos (brownout e jitter) foram resolvidos rapidamente. Já o reconhecimento facial exigiu refatoração pesada, e foi onde as sete fases deixaram mais lições:

1. **Diagnosticar antes de corrigir.** O "Efeito Sopa" só foi entendido quando o `avaliar_limiar.py` mostrou, com números, que o problema estava na média e não na câmera.
2. **Ajuste fino de algoritmo vale mais que hardware melhor.** Largar os centroides pela Amostra Mais Próxima, comprimir os histogramas e usar a FPU nativamente pesaram mais do que trocar de placa ou aumentar a resolução da câmera.
3. **Meça os gargalos.** Subir o baud rate de 115200 para 460800 e reduzir o quadro do Haar à metade foram ganhos enormes, e baratos, obtidos por medir antes de otimizar.
4. **Tempo real é disciplina.** Sem `delay()` longo, com tarefas separadas e máquina de estados, o sistema continua responsivo enquanto a porta se move.
5. **Cadastro e produção precisam falar a mesma língua.** O mesmo pré-processamento nos dois lados é condição para a distância fazer sentido.

O projeto deixou de ser uma prova de conceito para se consolidar como um sistema biométrico de tempo real que roda inteiro em microcontrolador.

## 15. Glossário

| Termo | Significado |
| :---- | :---- |
| **Pixel** | Menor ponto da imagem; em cinza, um número de 0 a 255. |
| **Haar Cascade (Viola-Jones)** | Detector de rostos que procura padrões claros e escuros (como olhos mais escuros que as bochechas). |
| **Tan & Triggs** | Sequência gama + DoG + CLAHE para tirar o efeito da iluminação. |
| **CLAHE** | Equalização de contraste por blocos, com limite para não amplificar ruído. |
| **LBP / MB-LBP** | Código binário que descreve a textura local; a versão MB usa blocos em vez de pixels soltos. |
| **Padrão uniforme** | Código LBP com no máximo 2 transições 0↔1; 58 deles, mais 1 balde de ruído = 59. |
| **Imagem integral** | Tabela de somas acumuladas que permite somar qualquer retângulo com 4 leituras. |
| **Normalização L1** | Dividir cada valor do histograma pela soma, para comparar regiões de tamanhos diferentes. |
| **Centroide** | Média de todas as fotos de uma pessoa (abordagem abandonada). |
| **Nearest Neighbor (1-NN)** | Classificar pela foto individual mais parecida do banco. |
| **Qui-Quadrado (χ²)** | Distância entre histogramas: soma de `(a-b)² / (a+b)`. |
| **FAR / FRR / EER** | Falsa aceitação / falsa rejeição / ponto onde as duas são iguais. |
| **Leave-one-out** | Teste que retira uma foto do banco e a usa como visitante. |
| **FPU** | Unidade de hardware para contas com `float`. |
| **FreeRTOS** | Sistema operacional de tempo real que roda na ESP32 e divide o trabalho em tarefas. |
| **FSM** | Máquina de estados finitos: o sistema está sempre em um estado e muda por eventos. |
| **Debounce** | Exigir várias confirmações seguidas antes de agir, para ignorar leituras isoladas. |
| **ESP-NOW** | Protocolo de rádio entre ESP32 pelo endereço MAC, sem roteador. |
| **Jitter / EMI** | Tremor do servo causado por interferência eletromagnética no pino de sinal. |
| **Brownout** | Queda de tensão que reinicia a placa. |
| **Baud rate** | Velocidade da Serial em símbolos por segundo (bits, na prática). |
