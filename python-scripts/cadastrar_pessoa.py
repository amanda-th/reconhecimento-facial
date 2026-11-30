import cv2
import os
import sys
import numpy as np
import glob
import re
import csv
import os
from datetime import datetime
import tkinter as tk
from tkinter import simpledialog

# =========================================================================
# 1. CONFIGURAÇÕES GERAIS E TABELA UNIFORME
# Defesa Acadêmica: Reduzimos a extração de 256 padrões binários para apenas 59.
# Isso economiza memória na ESP32 e remove "ruídos" da imagem, focando apenas
# em texturas reais (bordas, quinas e áreas planas).
# =========================================================================
WIDTH = 64
HEIGHT = 64
BLOCO = 3
GRID_X = 5
GRID_Y = 5
TAM_REGIAO = 3 * BLOCO
BINS = 59 # 58 padrões uniformes + 1 bin que agrupa todo o ruído não-uniforme
TAMANHO_VETOR = GRID_X * GRID_Y * BINS # Reduziu de 6400 para 1475 floats

pasta_processadas = 'imagens_processadas'
pasta_brutas = 'rostos_brutos'

if not os.path.exists(pasta_processadas):
    os.makedirs(pasta_processadas)
os.makedirs(pasta_brutas, exist_ok=True)

def _tabela_uniforme():
    # Conta transições (0 para 1 e 1 para 0). Se <= 2, é padrão uniforme (textura útil).
    def trans(c):
        b = [(c >> i) & 1 for i in range(8)]
        return sum(b[i] != b[(i + 1) % 8] for i in range(8))
    tab = np.full(256, 58, dtype=np.uint8)
    k = 0
    for c in range(256):
        if trans(c) <= 2:
            tab[c] = k
            k += 1
    return tab

TAB59 = _tabela_uniforme()

# =========================================================================
# 2. PRÉ-PROCESSAMENTO: TAN & TRIGGS E MB-LBP VETORIZADO
# =========================================================================
def aplicar_tan_triggs(imagem_cortada):
    gamma = 0.2
    img_float = imagem_cortada.astype(np.float32) / 255.0
    img_gama = np.power(img_float, gamma) * 255.0
    
    blur1 = cv2.GaussianBlur(img_gama, (0, 0), 1.0)
    blur2 = cv2.GaussianBlur(img_gama, (0, 0), 2.0)
    dog = blur1 - blur2
    
    dog_normalizado = cv2.normalize(dog, None, 0, 255, cv2.NORM_MINMAX)
    dog_uint8 = dog_normalizado.astype(np.uint8)
    
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8,8))
    return clahe.apply(dog_uint8)

def extrair_nome(caminho_arquivo):
    nome_base = os.path.basename(caminho_arquivo)
    nome_base = os.path.splitext(nome_base)[0]
    nome_base = re.sub(r'_\d+$', '', nome_base)
    nome_base = re.split(r'_202', nome_base)[0]
    nome_base = re.sub(r'\d+', '', nome_base)
    return nome_base.lower()

# OTIMIZAÇÃO: MB-LBP totalmente vetorizado com NumPy (Extremamente Rápido)
def extrair_lbph(img_gray):
    # O que o cv2.integral faz?
    # RESPOSTA: Ele cria uma matriz onde cada pixel é a soma de todos os pixels 
    # acima e à esquerda dele. Isso permite calcular a soma de QUALQUER bloco 3x3
    # fazendo apenas 4 leituras na memória, deixando o algoritmo O(1) em velocidade.
    integral = cv2.integral(img_gray).astype(np.int32)
    
    # OTIMIZAÇÃO COM NUMPY: Em vez de laços 'for' duplos (que são lentos em Python),
    # usamos fatiamento de matrizes (slices). O NumPy roda isso em linguagem C nativa
    # por baixo dos panos, o que faz a geração do banco demorar milissegundos.
    S = integral[BLOCO:, BLOCO:] - integral[:-BLOCO, BLOCO:] - integral[BLOCO:, :-BLOCO] + integral[:-BLOCO, :-BLOCO]
    
    out_h = HEIGHT - TAM_REGIAO + 1
    out_w = WIDTH - TAM_REGIAO + 1
    
    soma_centro = S[BLOCO : BLOCO + out_h, BLOCO : BLOCO + out_w]
    codigo = np.zeros((out_h, out_w), dtype=np.uint8)
    
    dx = [0, 1, 2, 2, 2, 1, 0, 0]
    dy = [0, 0, 0, 1, 2, 2, 2, 1]
    
    # Compara o bloco central com os 8 vizinhos usando máscaras booleanas
    for i in range(8):
        nx, ny = dx[i] * BLOCO, dy[i] * BLOCO
        soma_vizinho = S[ny : ny + out_h, nx : nx + out_w]
        codigo |= ((soma_vizinho >= soma_centro).astype(np.uint8) << i)
        
    resultado = np.zeros((HEIGHT, WIDTH), dtype=np.uint8)
    # TAB59[codigo] substitui os valores binários pelo equivalente uniforme instantaneamente
    resultado[TAM_REGIAO//2 : TAM_REGIAO//2 + out_h, TAM_REGIAO//2 : TAM_REGIAO//2 + out_w] = TAB59[codigo]

    vetor_lbph = np.zeros(TAMANHO_VETOR, dtype=np.float64)
    w_bloco, h_bloco = WIDTH // GRID_X, HEIGHT // GRID_Y
    
    for gy in range(GRID_Y):
        for gx in range(GRID_X):
            offset = (gy * GRID_X + gx) * BINS
            x_inicio, y_inicio = gx * w_bloco, gy * h_bloco
            x_fim = WIDTH if gx == GRID_X - 1 else (gx + 1) * w_bloco
            y_fim = HEIGHT if gy == GRID_Y - 1 else (gy + 1) * h_bloco
            
            bloco_recorte = resultado[y_inicio:y_fim, x_inicio:x_fim]
            hist, _ = np.histogram(bloco_recorte, bins=BINS, range=(0, BINS))
            
            soma = hist.sum()
            # NORMALIZAÇÃO L1: Se não dividirmos pela soma, os blocos maiores 
            # (nas bordas da imagem de 64x64) pesariam mais que os do centro.
            if soma > 0:
                vetor_lbph[offset : offset + BINS] = hist.astype(np.float64) / soma
            else:
                vetor_lbph[offset : offset + BINS] = hist.astype(np.float64)
                
    return vetor_lbph

# =========================================================================
# 3. INTERFACE DE CAPTURA E PIP (Picture-in-Picture)
# =========================================================================
root = tk.Tk()
root.withdraw() 
nome_usuario = simpledialog.askstring("Cadastro", "Digite o nome do usuario (sem espacos):")

if not nome_usuario:
    print("Operação cancelada.")
    sys.exit()
nome_usuario = nome_usuario.strip()

pasta_script = os.path.dirname(os.path.abspath(__file__))
caminho_cascade = os.path.join(pasta_script, 'haarcascade_frontalface_default.xml')

#cap = cv2.VideoCapture(0, cv2.CAP_DSHOW) 
cap = cv2.VideoCapture(0)
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

face_cascade = cv2.CascadeClassifier(caminho_cascade)

print(f"\n[1/3] CAPTURANDO FOTOS PARA: {nome_usuario}")
print("Pressione 'c' para tirar a foto (faça umas 5 ou 6). Pressione 'q' quando terminar.")

contador = 1
carimbo = datetime.now().strftime("%Y%m%d%H%M%S")   

# Base do PiP
tamanho_pip = 128
pip_atual = np.zeros((tamanho_pip, tamanho_pip, 3), dtype=np.uint8)
cv2.putText(pip_atual, "SEM ROSTO", (25, 64), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

while True:
    ret, frame = cap.read()
    if not ret: break

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(100, 100))
    imagem_processada = None
    recorte_bruto = None

    if len(faces) > 0:
        # Pega a face com maior área (evita bugar pegando rosto no fundo)
        maior_rosto = max(faces, key=lambda rect: rect[2] * rect[3])
        (x, y, w, h) = maior_rosto
        
        pad = int(0.25 * w)
        py0, py1 = max(0, y - pad), min(gray.shape[0], y + h + pad)
        px0, px1 = max(0, x - pad), min(gray.shape[1], x + w + pad)
        recorte_bruto = gray[py0:py1, px0:px1].copy()
        caixa_rel = (x - px0, y - py0, w, h)   
        
        rosto_cortado = gray[y:y+h, x:x+w]
        
        # PERGUNTA DA BANCA: Por que INTER_AREA?
        # RESPOSTA: Porque redimensionamentos que encolhem a imagem (downsampling)
        # criam artefatos e distorcem texturas caso usemos o padrão Linear.
        resized = cv2.resize(rosto_cortado, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        
        imagem_processada = aplicar_tan_triggs(resized)
        
        # Desenha a caixa verde na tela principal
        cv2.rectangle(frame, (x, y), (x+w, y+h), (0, 255, 0), 2)
        
        # Atualiza o PiP com o rosto processado
        pip_bgr = cv2.cvtColor(imagem_processada, cv2.COLOR_GRAY2BGR)
        pip_atual = cv2.resize(pip_bgr, (tamanho_pip, tamanho_pip))
    else:
        # Volta pro "SEM ROSTO" se perder a detecção
        pip_atual = np.zeros((tamanho_pip, tamanho_pip, 3), dtype=np.uint8)
        cv2.putText(pip_atual, "SEM ROSTO", (25, 64), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    
    # Desenha o PiP no frame principal
    H, W = frame.shape[:2]
    x_pip = W - tamanho_pip - 20
    y_pip = 20
    frame[y_pip:y_pip+tamanho_pip, x_pip:x_pip+tamanho_pip] = pip_atual
    cv2.rectangle(frame, (x_pip, y_pip), (x_pip+tamanho_pip, y_pip+tamanho_pip), (255, 255, 255), 1)
    cv2.putText(frame, "VISAO LBP", (x_pip, y_pip - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)

    # Textos da interface de cadastro
    cv2.putText(frame, "CADASTRAR PESSOA", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (100, 220, 50), 2)
    cv2.putText(frame, f"ALVO: {nome_usuario.upper()}", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.putText(frame, f"FOTOS SALVAS: {contador - 1}", (10, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 255), 1)

    # Exibe a janela única
    cv2.imshow("CADASTRAR PESSOA", frame)
    key = cv2.waitKey(1) & 0xFF
    
    if key == ord('c') and imagem_processada is not None:
        arq = f"{nome_usuario}_{carimbo}_{contador}.png"          
        cv2.imwrite(os.path.join(pasta_processadas, arq), imagem_processada)
        cv2.imwrite(os.path.join(pasta_brutas, arq), recorte_bruto)
        with open(os.path.join(pasta_brutas, 'caixas.csv'), 'a', newline='') as fcsv:
            csv.writer(fcsv).writerow([arq, *caixa_rel])
        print(f" -> Foto {contador} salva com sucesso!")
        contador += 1
    elif key == ord('q'):
        break

cap.release()
cv2.destroyAllWindows()

# =========================================================================
# 4. GERAÇÃO DO BANCO EM .H E EXPORTAÇÃO NATIVA (FLOAT)
# =========================================================================
print("\n[2/3] CALCULANDO MATRIZES LBP DE TODA A TURMA...")

agrupamento_pessoas = {}
arquivos = (glob.glob(os.path.join(pasta_processadas, "*.jpg")) + 
            glob.glob(os.path.join(pasta_processadas, "*.jpeg")) + 
            glob.glob(os.path.join(pasta_processadas, "*.bmp")) + 
            glob.glob(os.path.join(pasta_processadas, "*.png")))

for arquivo in arquivos:
    nome = extrair_nome(arquivo)
    img = cv2.imread(arquivo, cv2.IMREAD_GRAYSCALE)
    if img is None: continue
    
    # Faltava o INTER_AREA aqui para ficar matematicamente igual à câmera
    img_redimensionada = cv2.resize(img, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
    vetor = extrair_lbph(img_redimensionada)
    
    if nome not in agrupamento_pessoas:
        agrupamento_pessoas[nome] = []
    agrupamento_pessoas[nome].append(vetor)

# =========================================================================
# PARTE 3: CRIANDO O .H (Agora com lookup table e todos os vetores)
# =========================================================================
import os
pasta_script = os.path.dirname(os.path.abspath(__file__))
caminho_banco = os.path.join(pasta_script, '..', 'esp-code', 'esp-main', 'banco_rostos.h')

print(f"\n[3/3] GERANDO ARQUIVO C++ EM: {caminho_banco}")

try:
    todas_amostras = []
    labels_amostras = []
    nomes = list(agrupamento_pessoas.keys())

    for id_pessoa, nome in enumerate(nomes):
        for vetor in agrupamento_pessoas[nome]:
            todas_amostras.append(vetor)
            labels_amostras.append(id_pessoa)

    with open(caminho_banco, "w", encoding='utf-8') as f:
        f.write("#ifndef BANCO_ROSTOS_H\n#define BANCO_ROSTOS_H\n\n#include <Arduino.h>\n\n")
        f.write(f"const int NUM_PESSOAS = {len(nomes)};\n")
        # ... O resto do seu código continua normal daqui para baixo
        f.write(f"const int NUM_AMOSTRAS = {len(todas_amostras)};\n\n")
        
        f.write("const uint8_t TAB59[256] = {\n    ")
        f.write(", ".join(map(str, TAB59)))
        f.write("\n};\n\n")

        f.write("const char nomes_rostos[][256] = {\n")
        for i, nome in enumerate(nomes):
            f.write(f'    "{nome}"' + (",\n" if i < len(nomes)-1 else "\n"))
        f.write("};\n\n")
        
        f.write("const int labels_rostos[] = {\n    ")
        f.write(", ".join(map(str, labels_amostras)))
        f.write("\n};\n\n")
        
        f.write("const float banco_rostos[][1475] = {\n")
        for i, amostra in enumerate(todas_amostras):
            f.write("    {\n        ")
            # O que esse sufixo 'f' significa?
            # RESPOSTA: Isso avisa ao compilador da ESP32 que esses números são
            # ponto flutuante de precisão simples (float 32-bits). Assim o Xtensa LX6
            # joga a matemática direto para a FPU, acelerando brutalmente o algoritmo.
            valores_str = [f"{val:.6f}f" for val in amostra]
            for j in range(0, len(valores_str), 20):
                linha_valores = ", ".join(valores_str[j:j+20])
                if j + 20 >= len(valores_str):
                    f.write(linha_valores)
                else:
                    f.write(linha_valores + ",\n        ")
            f.write("\n    }" + (",\n" if i < len(todas_amostras)-1 else "\n"))
        f.write("};\n\n#endif\n")
        
    print("\n" + "="*50)
    print("(!) CADASTRO E BANCO DE DADOS CONCLUIDOS!")
    print(f"Total de pessoas na base: {len(nomes)}")
    print(f"Total de fotos salvas: {len(todas_amostras)}")
    print("="*50)

except Exception as e:
    print(f"ERRO ao tentar salvar na pasta 'esp-main': {e}")