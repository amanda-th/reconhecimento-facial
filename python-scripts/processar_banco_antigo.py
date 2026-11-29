import cv2
import os
import numpy as np

# =========================================================================
# 1. PRÉ-PROCESSAMENTO: FUNÇÃO DO ARTIGO (Tan & Triggs)
# DEFESA PDI: Esta é a implementação do artigo clássico para mitigar problemas
# de iluminação. Ela é aplicada offline no banco de dados para garantir que a 
# textura extraída das fotos antigas seja matematicamente comparável à textura
# capturada ao vivo pela webcam.
# =========================================================================
def aplicar_tan_triggs(imagem_cortada):
    # Comprime a faixa dinâmica (clareia regiões de sombra dura)
    gamma = 0.2
    img_float = imagem_cortada.astype(np.float32) / 255.0
    img_gama = np.power(img_float, gamma) * 255.0
    
    # Difference of Gaussians (DoG): Subtrai as baixas frequências (luz geral)
    # e preserva as altas frequências (bordas, relevos e textura).
    blur1 = cv2.GaussianBlur(img_gama, (0, 0), 1.0)
    blur2 = cv2.GaussianBlur(img_gama, (0, 0), 2.0)
    dog = blur1 - blur2
    
    # CLAHE: Equalização de Histograma Limitada por Contraste.
    # Restaura o brilho da imagem sem estourar o ruído (clipLimit=2.0).
    dog_normalizado = cv2.normalize(dog, None, 0, 255, cv2.NORM_MINMAX)
    dog_uint8 = dog_normalizado.astype(np.uint8)
    
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8,8))
    return clahe.apply(dog_uint8)

# =========================================================================
# 2. CONFIGURAÇÕES DE DIRETÓRIOS E CASCADE
# =========================================================================
pasta_origem = 'imagens'
pasta_destino = 'imagens_processadas'

# Cria a pasta de destino se não existir (Pipeline de automação)
if not os.path.exists(pasta_destino):
    os.makedirs(pasta_destino)

# Carrega a IA de detecção do OpenCV baseada em características de Haar
face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')

WIDTH = 64
HEIGHT = 64
rostos_processados = 0
rostos_nao_encontrados = []

print(f"Iniciando varredura na pasta '{pasta_origem}'...\n")

# =========================================================================
# 3. PROCESSAMENTO EM LOTE (BATCH PROCESSING)
# DEFESA PDI: Este loop varre o dataset cru. Ele ignora formatos inválidos,
# detecta o rosto, padroniza a geometria e exporta a textura limpa.
# =========================================================================
for nome_arquivo in os.listdir(pasta_origem):
    # Filtra arquivos de imagem, independente da extensão original (Limpeza de Dados)
    if not nome_arquivo.lower().endswith(('.jpg', '.jpeg', '.png', '.bmp')):
        continue
        
    caminho_completo = os.path.join(pasta_origem, nome_arquivo)
    imagem_original = cv2.imread(caminho_completo)
    
    if imagem_original is None:
        print(f"Erro ao ler a imagem: {nome_arquivo}")
        continue

    # O Haar Cascade processa muito mais rápido em um canal único (escala de cinza)
    gray = cv2.cvtColor(imagem_original, cv2.COLOR_BGR2GRAY)
    
    # ---------------------------------------------------------
    # DETECÇÃO OFFLINE (Parâmetros mais lentos e minuciosos)
    # ---------------------------------------------------------
    # PERGUNTA DA BANCA: "Por que aqui o scaleFactor é 1.05 e na câmera é 1.15?"
    # RESPOSTA: "Como isso é um processamento em lote offline, não me importo com o FPS. 
    # Um scaleFactor de 1.05 varre a imagem de 5% em 5%, achando rostos com muito 
    # mais precisão do que os saltos de 15% usados ao vivo para poupar a CPU."
    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.05, minNeighbors=3, minSize=(30, 30))

    if len(faces) > 0:
        # Extrai a caixa delimitadora (Bounding Box)
        (x, y, w, h) = faces[0] 
        
        # 1. Recorta o rosto
        rosto_cortado = gray[y:y+h, x:x+w]
        
        # 2. Padroniza o tamanho para 64x64 usando a interpolação geométrica correta
        # (INTER_AREA impede artefatos ao reduzir a imagem, preservando a textura para o LBP).
        resized = cv2.resize(rosto_cortado, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        
        # 3. Aplica o filtro de iluminação
        rosto_final = aplicar_tan_triggs(resized)
        
        # 4. EXPORTAÇÃO LOSSLESS (SEM PERDAS)
        # DEFESA PDI: Por que forçar '.png'? Imagens em '.jpg' sofrem compressão com perdas (lossy), 
        # o que cria distorções e bloquinhos ao redor dos pixels. Como o LBP é extremamente 
        # sensível aos vizinhos de cada pixel, salvar em '.png' garante compressão sem perdas (lossless).
        nome_sem_extensao = os.path.splitext(nome_arquivo)[0]
        novo_nome_arquivo = f"{nome_sem_extensao}.png"
        caminho_salvar = os.path.join(pasta_destino, novo_nome_arquivo)
        
        # Salva na nova pasta
        cv2.imwrite(caminho_salvar, rosto_final)
        
        print(f"[OK] Processado: {nome_arquivo} -> {novo_nome_arquivo}")
        rostos_processados += 1
    else:
        print(f"[FALHA] Nenhum rosto detectado em: {nome_arquivo}")
        rostos_nao_encontrados.append(nome_arquivo)

print("\n=======================================================")
print(f"Processamento concluído! {rostos_processados} rostos convertidos e salvos como PNG.")
if rostos_nao_encontrados:
    print(f"Atenção: O algoritmo não encontrou rostos nestas fotos: {rostos_nao_encontrados}")
print(f"As imagens (.png) prontas para a ESP32 estão na pasta '{pasta_destino}'.")