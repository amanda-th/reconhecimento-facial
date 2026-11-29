#include <Arduino.h>
#include <esp_now.h>
#include <WiFi.h>
#include <ESP32Servo.h>

#define PINO_SERVO 18
#define PINO_LED_VERDE 19 
#define PINO_LED_VERMELHO 21

Servo tranca;

// =========================================================================
// 1. MÁQUINA DE ESTADOS (FSM - Finite State Machine)
// DEFESA TEMPO REAL: Um sistema reativo não pode usar "delay()", senão fica surdo.
// Dividimos a porta em 4 estados lógicos. Ela só transita de um estado para o outro 
// quando um evento acontece (tempo esgotado ou ordem de rádio).
// =========================================================================
enum EstadoPorta {
    TRANCADA,
    MOVENDO_PARA_ABRIR,
    ABERTA,
    MOVENDO_PARA_FECHAR
};

EstadoPorta estadoAtual = TRANCADA;

// Variáveis para rastreamento de tempo assíncrono (usando millis)
unsigned long tempoAbertura = 0;
unsigned long tempoInicioMovimento = 0;
unsigned long tempoUltimoFechamento = 0;

const unsigned long TEMPO_PERMANENCIA = 5000;
const unsigned long TEMPO_MOVIMENTO_SERVO = 800; // Tempo mecânico para o giro de 90 graus
const unsigned long TEMPO_COOLDOWN = 3000;       // Evita condições de corrida (receber ordem enquanto fecha)

volatile bool solicitarAbertura = false;
volatile bool solicitarFechamento = false;

// =========================================================================
// 2. FILTRO DE DEBOUNCE (SEGURANÇA DE SOFTWARE)
// =========================================================================
int contadorReconhecimento = 0;
const int FOTOS_NECESSARIAS = 3; // O sistema exige 3 confirmações de rádio seguidas para agir.

typedef struct struct_mensagem {
    bool reconhecido;
} struct_mensagem;

struct_mensagem dadosRecebidos;

// =========================================================================
// 3. INTERRUPÇÃO DE RÁDIO (CALLBACK DO ESP-NOW)
// DEFESA TEMPO REAL: Uma função de interrupção (ISR/Callback) tem de ser 
// executada na velocidade da luz. Não podemos colocar "Serial.print" ou "delay" aqui,
// senão a placa sofre um crash. O Callback apenas altera variáveis (flags).
// =========================================================================
void OnDataRecv(const uint8_t * mac, const uint8_t *incomingData, int len) {
    memcpy(&dadosRecebidos, incomingData, sizeof(dadosRecebidos));
    
    // Só processa rádio se a porta estiver trancada e fora do tempo de cooldown
    if (estadoAtual == TRANCADA) {
        if (millis() - tempoUltimoFechamento > TEMPO_COOLDOWN) {
            if (dadosRecebidos.reconhecido == true) {
                contadorReconhecimento++;
                // Debounce: Só levanta a bandeira de abertura após 3 acertos seguidos
                if (contadorReconhecimento >= FOTOS_NECESSARIAS) {
                    solicitarAbertura = true;
                    contadorReconhecimento = 0; 
                }
            } else {
                // Se receber um "Negado" a meio da contagem, zera tudo (falso positivo abortado)
                contadorReconhecimento = 0;
                solicitarFechamento = true; 
            }
        }
    }
}

// =========================================================================
// 4. INICIALIZAÇÃO E PROTEÇÃO DE HARDWARE
// =========================================================================
void setup() {
    Serial.begin(115200);
    
    pinMode(PINO_LED_VERDE, OUTPUT);
    pinMode(PINO_LED_VERMELHO, OUTPUT);
    
    // INICIALIZAÇÃO SEGURA DO SERVO
    tranca.attach(PINO_SERVO);
    tranca.write(0);
    delay(500); // Único delay permitido (no boot) para garantir o zero mecânico
    tranca.detach();

    // DEFESA DE HARDWARE (MITIGAÇÃO DE EMI/JITTER):
    // Quando o servo sofre detach, o pino fica flutuante e atua como uma antena.
    // Como o ESP-NOW emite rajadas de rádio (RF), essa energia entrava no pino e 
    // fazia o servo tremer (Jitter). Forçar o pino para LOW (0V) aterra o sinal.
    pinMode(PINO_SERVO, OUTPUT); 
    digitalWrite(PINO_SERVO, LOW);
    
    digitalWrite(PINO_LED_VERDE, LOW);
    digitalWrite(PINO_LED_VERMELHO, HIGH); 
    
    WiFi.mode(WIFI_STA);
    if (esp_now_init() != ESP_OK) {
        Serial.println("Erro ESP-NOW");
        return;
    }
    
    // Regista a função que será chamada automaticamente quando chegar um pacote
    esp_now_register_recv_cb(esp_now_recv_cb_t(OnDataRecv));
}

// =========================================================================
// 5. LOOP ASSÍNCRONO (MOTOR DA MÁQUINA DE ESTADOS)
// DEFESA TEMPO REAL: Como não usamos "delay()", o loop corre milhares de 
// vezes por segundo. Ele apenas olha para o relógio (millis) e para as flags,
// processando a mecânica sem nunca deixar o processador surdo para o rádio.
// =========================================================================
void loop() {
    switch (estadoAtual) {
        case TRANCADA:
            // Transição ativada pela flag do Callback do Rádio
            if (solicitarAbertura) {
                solicitarAbertura = false;
                solicitarFechamento = false;
                
                digitalWrite(PINO_LED_VERDE, HIGH);
                digitalWrite(PINO_LED_VERMELHO, LOW);
                
                // Liga o PWM apenas quando precisa de mover
                tranca.attach(PINO_SERVO);
                tranca.write(90);
                
                estadoAtual = MOVENDO_PARA_ABRIR;
                tempoInicioMovimento = millis();
                Serial.println("ACESSO LIBERADO: Iniciando abertura...");
            }
            else if (solicitarFechamento) {
                solicitarFechamento = false;
                digitalWrite(PINO_LED_VERDE, LOW);
                digitalWrite(PINO_LED_VERMELHO, HIGH);
            }
            break;
            
        case MOVENDO_PARA_ABRIR:
            // Em vez de "delay(800)", usamos o millis() para perguntar: "Já passaram 800ms?"
            if (millis() - tempoInicioMovimento >= TEMPO_MOVIMENTO_SERVO) {
                tranca.detach(); // Corta o PWM para poupar energia e evitar Jitter
                
                // Aterra o pino para matar o ruído de RF (Antena)
                pinMode(PINO_SERVO, OUTPUT); 
                digitalWrite(PINO_SERVO, LOW); 
                
                estadoAtual = ABERTA;
                tempoAbertura = millis();
                Serial.println("Porta fisicamente aberta.");
            }
            break;
            
        case ABERTA:
            if (millis() - tempoAbertura >= TEMPO_PERMANENCIA) {
                digitalWrite(PINO_LED_VERDE, LOW);
                digitalWrite(PINO_LED_VERMELHO, HIGH);
                
                tranca.attach(PINO_SERVO);
                tranca.write(0); // Manda fechar
                
                estadoAtual = MOVENDO_PARA_FECHAR;
                tempoInicioMovimento = millis();
                Serial.println("Tempo esgotado: Iniciando fechamento...");
            }
            break;
            
        case MOVENDO_PARA_FECHAR:
            if (millis() - tempoInicioMovimento >= TEMPO_MOVIMENTO_SERVO) {
                tranca.detach();
                
                // Aterra o pino novamente
                pinMode(PINO_SERVO, OUTPUT); 
                digitalWrite(PINO_SERVO, LOW); 
                
                estadoAtual = TRANCADA;
                tempoUltimoFechamento = millis();
                solicitarAbertura = false; 
                Serial.println("Porta fisicamente trancada. Cooldown ativado.");
            }
            break;
    }
    
    // Pequeno atraso cede CPU para as tarefas de sistema do Wi-Fi/ESP-NOW operarem no background
    delay(10); 
}