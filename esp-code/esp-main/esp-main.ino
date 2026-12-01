#include <Arduino.h>
#include <math.h>
#include <WiFi.h>
#include <esp_now.h>

#include "banco_rostos.h" 

// COMPILAR RÁPIDO NO LINUX (MUDE PRA SUA PLACA) E UPAR PRA ESP
// arduino-cli compile --upload --port /dev/ttyUSB0 --fqbn esp32:esp32:esp32cam esp-code/esp-main/esp-main.ino

// =========================================================================
// 1. CONFIGURAÇÕES DO LBP E COMPRESSÃO
// =========================================================================
#define BLOCO 3
#define GRID_X 5
#define GRID_Y 5
#define BINS 59 // OTIMIZAÇÃO: 58 Padrões Uniformes + 1 Ruído (caiu de 256 para 59)
#define TAMANHO_VETOR 1475 // 25 regiões * 59 bins = 1475. O vetor ficou 4x menor.

#define WIDTH 64
#define HEIGHT 64
#define FRAME_SIZE (WIDTH * HEIGHT)

// =========================================================================
// 2. MATRIZ DE PESOS (WEIGHTED LBP)
// DEFESA PDI: Esta matriz corrige o problema de sombras e barbas no queixo.
// Multiplicamos o erro nos olhos/nariz por 2.0 (peso alto para feições fixas)
// e esmagamos o erro no queixo para 0.2 (peso baixo para ruídos variáveis).
// =========================================================================
const float PESOS_REGIAO[25] = {
    0.5f, 1.0f, 1.0f, 1.0f, 0.5f, // Testa e Fundo
    0.5f, 2.0f, 2.0f, 2.0f, 0.5f, // Olhos e Sobrancelhas (Biometria Rígida)
    0.5f, 2.0f, 2.0f, 2.0f, 0.5f, // Nariz (Biometria Rígida)
    0.5f, 1.5f, 1.5f, 1.5f, 0.5f, // Boca (Pode variar com expressões)
    0.2f, 0.5f, 0.5f, 0.5f, 0.2f  // Queixo e Pescoço (Muito ruído de sombra)
};

// Matrizes globais para processamento na RAM
uint8_t inputImage[HEIGHT][WIDTH];
int integralImage[HEIGHT + 1][WIDTH + 1];
uint8_t resultadoLBP[HEIGHT][WIDTH];
int vetorLBPH[TAMANHO_VETOR];
float vetorLBPH_norm[TAMANHO_VETOR];

// MAC Address da segunda ESP32 (Atuador)
uint8_t macESP2[] = {0x20, 0x9B, 0xA9, 0x8F, 0xFC, 0xE4}; 

typedef struct struct_mensagem {
    bool reconhecido;
} struct_mensagem;

struct_mensagem dadosEnvio;
esp_now_peer_info_t peerInfo;

// Handle para o FreeRTOS avisar o Core 1 que a imagem chegou
TaskHandle_t TaskProcess_Handle;

// =========================================================================
// 3. MATEMÁTICA OTIMIZADA: IMAGEM INTEGRAL
// DEFESA PDI: Em vez de somar 9 pixels repetidas vezes para cada bloco 3x3,
// a Imagem Integral permite calcular a soma de QUALQUER retângulo fazendo
// apenas 4 leituras na memória. Isso tira o algoritmo de O(N^2) para O(1).
// =========================================================================
int somaBloco(int x, int y, int tamanho) {
    int x1 = x; int y1 = y; int x2 = x + tamanho; int y2 = y + tamanho;
    return integralImage[y2][x2] - integralImage[y1][x2] - integralImage[y2][x1] + integralImage[y1][x1];
}

// =========================================================================
// 4. CLASSIFICAÇÃO: DISTÂNCIA QUI-QUADRADO (CHI-SQUARE) PONDERADA
// DEFESA PDI: O Qui-Quadrado relativiza o erro (dif^2 / soma). Isso impede
// que um padrão de textura muito grande engula os padrões pequenos e raros 
// (que carregam muita identidade).
// =========================================================================
float calcularDistanciaChi2Ponderada(const float *vetorNovaFoto, const float *vetorAmostra) {
    float dist = 0.0f;
    int i = 0; 

    // OTIMIZAÇÃO: Loop aninhado evita fazer divisões repetidas para descobrir 
    // a qual região o bin pertence.
    for (int celula = 0; celula < 25; celula++) {
        float peso = PESOS_REGIAO[celula];

        // Loop interno: 59 bins por região
        for (int bin = 0; bin < 59; bin++) {
            float a = vetorNovaFoto[i];
            float b = vetorAmostra[i];

            // 1e-9f previne divisão por zero matemática se os dois bins forem vazios
            if (a + b > 1e-9f) {
                float dif = a - b;
                dist += peso * ((dif * dif) / (a + b));
            }
            i++; 
        }
    }
    return dist;
}

// =========================================================================
// 5. TAREFA 1: AQUISIÇÃO SERIAL (CORE 0 - I/O)
// DEFESA TEMPO REAL: Fixamos a leitura de hardware no Núcleo 0. 
// Ele não faz contas matemáticas, apenas empacota os 4.096 bytes da USB.
// =========================================================================
void receiveSerialTask(void *pvParameters) {
    for (;;) {
        if (Serial.available() > 0) {
            if (Serial.read() == 'S') {
                size_t lidos = Serial.readBytes((uint8_t*)inputImage, FRAME_SIZE);
                if (lidos == FRAME_SIZE) {
                    // "Toca a campainha" para acordar o Núcleo 1
                    xTaskNotifyGive(TaskProcess_Handle);
                }
            }
        }
        vTaskDelay(pdMS_TO_TICKS(2)); 
    }
}

// =========================================================================
// 6. TAREFA 2: PROCESSAMENTO DIGITAL DE IMAGEM - PDI (CORE 1 - MATEMÁTICA)
// DEFESA TEMPO REAL: Este núcleo dorme (sem gastar CPU) até a imagem inteira
// chegar. Quando acorda, dedica 100% do clock à Visão Computacional.
// =========================================================================
void processImageTask(void *pvParameters) {
    int dx[8] = {0, 1, 2, 2, 2, 1, 0, 0};
    int dy[8] = {0, 0, 0, 1, 2, 2, 2, 1};
    int tamanhoRegiao = 3 * BLOCO;

    for (;;) {
        // Dorme esperando o gatilho do Core 0
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);

        // A. CONSTRUÇÃO DA IMAGEM INTEGRAL
        for (int x = 0; x <= WIDTH; x++) integralImage[0][x] = 0;
        for (int y = 0; y <= HEIGHT; y++) integralImage[y][0] = 0;

        for (int y = 1; y <= HEIGHT; y++) {
            for (int x = 1; x <= WIDTH; x++) {
                integralImage[y][x] = inputImage[y - 1][x - 1]
                    + integralImage[y - 1][x]
                    + integralImage[y][x - 1]
                    - integralImage[y - 1][x - 1];
            }
        }

        // B. EXTRAÇÃO DO MB-LBP
        memset(resultadoLBP, 0, sizeof(resultadoLBP)); 
        for (int y = 0; y <= HEIGHT - tamanhoRegiao; y++) {
            for (int x = 0; x <= WIDTH - tamanhoRegiao; x++) {
                int cx = x + BLOCO; int cy = y + BLOCO;
                int somaCentro = somaBloco(cx, cy, BLOCO);
                uint8_t codigo = 0;
                
                for (int i = 0; i < 8; i++) {
                    if (somaBloco(x + dx[i]*BLOCO, y + dy[i]*BLOCO, BLOCO) >= somaCentro) {
                        codigo |= (1 << i);
                    }
                }
                // Aplica o filtro de padrões uniformes direto na atribuição
                resultadoLBP[y + tamanhoRegiao/2][x + tamanhoRegiao/2] = TAB59[codigo];
            }
        }

        // C. GERAÇÃO DOS HISTOGRAMAS E NORMALIZAÇÃO L1
        memset(vetorLBPH, 0, sizeof(vetorLBPH));
        int wBloco = WIDTH / GRID_X;
        int hBloco = HEIGHT / GRID_Y;

        for (int gy = 0; gy < GRID_Y; gy++) {
            for (int gx = 0; gx < GRID_X; gx++) {
                int offset = (gy * GRID_X + gx) * BINS;
                int xFim = (gx == GRID_X - 1) ? WIDTH : (gx + 1) * wBloco;
                int yFim = (gy == GRID_Y - 1) ? HEIGHT : (gy + 1) * hBloco;

                for (int y = gy * hBloco; y < yFim; y++) {
                    for (int x = gx * wBloco; x < xFim; x++) {
                        vetorLBPH[offset + resultadoLBP[y][x]]++;
                    }
                }
                
                // DEFESA PDI (Normalização L1): Divide o bin pela soma total da região.
                // Impede que células da borda (que têm 16 pixels em vez de 12) dominem o resultado.
                float soma = 0.0f;
                for (int i = 0; i < BINS; i++) soma += vetorLBPH[offset + i];
                for (int i = 0; i < BINS; i++) {
                    vetorLBPH_norm[offset + i] = (soma > 0) ? (float)vetorLBPH[offset + i] / soma : 0.0f;
                }
            }
        }

        // D. BUSCA PELA AMOSTRA MAIS PRÓXIMA (NEAREST NEIGHBOR)
        float menorDistancia = 9999999.0f;
        int idIdentificado = 0; 
        
        for (int i = 0; i < NUM_AMOSTRAS; i++) {
            // Toda esta matemática ocorre na FPU (Unidade de Hardware Float de 32bits da ESP32)
            float distAtual = calcularDistanciaChi2Ponderada(vetorLBPH_norm, banco_rostos[i]);
            
            if (distAtual < menorDistancia) {
                menorDistancia = distAtual;
                idIdentificado = labels_rostos[i]; 
            }
            
            // Cede a CPU para o RTOS limpar tarefas de sistema e não ativar o Watchdog
            if (i > 0 && i % 50 == 0) vTaskDelay(pdMS_TO_TICKS(1));
        }

        // E. DECISÃO FINAL E TRANSMISSÃO RÁDIO
        // Limiar de segurança definido estatisticamente via avaliação FAR/FRR (Ponto EER)
        float threshold = 10.36f; // Limiar final
        bool ehOAluno = (menorDistancia <= threshold);

        dadosEnvio.reconhecido = ehOAluno;
        esp_now_send(macESP2, (uint8_t *) &dadosEnvio, sizeof(dadosEnvio));

        if (NUM_AMOSTRAS > 0) {
            if (ehOAluno) {
                Serial.printf("ACESSO LIBERADO! Identificado como: %s (Distancia: %.2f)\n", nomes_rostos[idIdentificado], menorDistancia);
            } else {
                Serial.printf("ACESSO NEGADO! (Parecido com %s, dist: %.2f)\n", nomes_rostos[idIdentificado], menorDistancia);
            }
        }
        Serial.println("OK");
    }
}

// =========================================================================
// 7. SETUP E ALOCAÇÃO DAS TAREFAS NO RTOS
// =========================================================================
void setup() {
    Serial.begin(460800); 
    Serial.setTimeout(500); 

    WiFi.mode(WIFI_STA);
    if (esp_now_init() != ESP_OK) return;

    memcpy(peerInfo.peer_addr, macESP2, 6);
    peerInfo.channel = 0;  
    peerInfo.encrypt = false;
    esp_now_add_peer(&peerInfo);

    // 1º Cria a tarefa de PDI (Núcleo 1). Ela gera o Handle para ser avisada.
    xTaskCreatePinnedToCore(processImageTask, "ProcTask", 8192, NULL, 2, &TaskProcess_Handle, 1);
    
    // 2º Cria a tarefa Serial (Núcleo 0). Ela usa o Handle para tocar a campainha.
    xTaskCreatePinnedToCore(receiveSerialTask, "RxTask", 4096, NULL, 1, NULL, 0);
}

// O loop principal é deletado pois todo o sistema corre sob a regência do FreeRTOS
void loop() { vTaskDelete(NULL); }