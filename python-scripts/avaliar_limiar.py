#!/usr/bin/env python3
"""
avaliar_limiar.py
-----------------
Este script é o "auditor estatístico". Ele analisa o banco de imagens para:
1. Provar matematicamente qual deve ser o limiar (Threshold).
2. Justificar a matriz de Pesos Regionais (descobrindo o queixo como fonte de ruído).
3. Comparar o "Efeito Sopa" (Centroide) contra a precisão do (Nearest Neighbor/Amostra).
"""
import argparse
import glob
import os
import re
from collections import Counter

import cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

W = H = 64
B = 3            
GRID = 5
DX = [0, 1, 2, 2, 2, 1, 0, 0]
DY = [0, 0, 0, 1, 2, 2, 2, 1]

# =========================================================================
# 1. PESOS REGIONAIS (WEIGHTED LBP)
# Defesa Acadêmica: A matriz abaixo destrói o "ruído de barba e sombras".
# Ao descobrir que a região inferior da grade 5x5 gerava muitos falsos negativos,
# esmagamos o peso da área do queixo para 0.2 e dobramos a área dos olhos para 2.0.
# O algoritmo é forçado a julgar a identidade pelas feições ósseas rígidas.
# =========================================================================
PESOS_FW = np.array([0.5, 1.0, 1.0, 1.0, 0.5,
                     0.5, 2.0, 2.0, 2.0, 0.5,
                     0.5, 2.0, 2.0, 2.0, 0.5,
                     0.5, 1.5, 1.5, 1.5, 0.5,
                     0.2, 0.5, 0.5, 0.5, 0.2])


# ----------------------------------------------------------------------------
# Leitura
# ----------------------------------------------------------------------------
def extrair_nome(caminho):
    nome = os.path.splitext(os.path.basename(caminho))[0]
    nome = re.sub(r"_\d+$", "", nome)
    nome = re.split(r"_202", nome)[0]
    return re.sub(r"\d+", "", nome).lower()

def carregar(pasta):
    arqs = []
    for ext in ("jpg", "jpeg", "png", "bmp"):
        arqs += glob.glob(os.path.join(pasta, f"*.{ext}"))
    imgs, nomes, caminhos = [], [], []
    for a in sorted(arqs):
        im = cv2.imread(a, cv2.IMREAD_GRAYSCALE)
        if im is None:
            continue
        imgs.append(cv2.resize(im, (W, H)))
        nomes.append(extrair_nome(a))
        caminhos.append(os.path.basename(a))
    return imgs, nomes, caminhos


# ----------------------------------------------------------------------------
# MB-LBP vetorizado (equivalente bit a bit ao loop do firmware / cadastrar_pessoa)
# ----------------------------------------------------------------------------
def codigos_mblbp(img):
    """Imagem 64x64 de códigos; borda de 4 px fica 0, como no firmware."""
    ii = cv2.integral(img).astype(np.int64)
    n = H - 3 * B + 1  

    def soma(ox, oy):
        return (ii[oy + B:oy + B + n, ox + B:ox + B + n] - ii[oy:oy + n, ox + B:ox + B + n]
                - ii[oy + B:oy + B + n, ox:ox + n] + ii[oy:oy + n, ox:ox + n])

    centro = soma(B, B)
    cod = np.zeros((n, n), dtype=np.uint8)
    for i in range(8):
        cod |= ((soma(DX[i] * B, DY[i] * B) >= centro).astype(np.uint8) << i)
    out = np.zeros((H, W), dtype=np.uint8)
    off = (3 * B) // 2
    out[off:off + n, off:off + n] = cod
    return out

def _tabela_uniforme():
    def trans(c):
        b = [(c >> i) & 1 for i in range(8)]
        return sum(b[i] != b[(i + 1) % 8] for i in range(8))
    tab, k = np.full(256, 58, dtype=np.int64), 0
    for c in range(256):
        if trans(c) <= 2:
            tab[c] = k
            k += 1
    return tab  

TAB59 = _tabela_uniforme()


def bordas(n, g, estilo):
    if estilo == "firmware":       
        t = n // g
        return [i * t for i in range(g)] + [n]
    return [round(i * n / g) for i in range(g + 1)]   

def feature(cod, cfg):
    if cfg["area"] == "valida":        
        cod = cod[4:60, 4:60]
    nb = 256
    if cfg["bins"] == 59:
        cod, nb = TAB59[cod], 59
    ys = bordas(cod.shape[0], GRID, cfg["cel"])
    xs = bordas(cod.shape[1], GRID, cfg["cel"])
    partes = []
    for gy in range(GRID):
        for gx in range(GRID):
            cel = cod[ys[gy]:ys[gy + 1], xs[gx]:xs[gx + 1]]
            h = np.bincount(cel.ravel(), minlength=nb).astype(np.float64)
            if cfg["norm"]:
                h /= h.sum()
            if cfg.get("sqrt"):
                h = np.sqrt(h)
            partes.append(h)
    return np.concatenate(partes)

VARIANTES = {
    "A atual (256 bins, contagem, euclid)":
        dict(area="completa", bins=256, norm=False, cel="firmware", dist="euclid"),
    "B 256 bins, L1 por celula, chi2":
        dict(area="completa", bins=256, norm=True, cel="firmware", dist="chi2"),
    "C uniforme 59, L1, chi2":
        dict(area="completa", bins=59, norm=True, cel="firmware", dist="chi2"),
    "F C + pesos do firmware (chi2 ponderado)":
        dict(area="completa", bins=59, norm=True, cel="firmware", dist="chi2", pesos="firmware"),
}

# =========================================================================
# 2. MÉTRICA DE DISTÂNCIA
# =========================================================================
def dist_vec(p, G, metrica, w=None):
    if metrica == "euclid":
        # A Distância Euclidiana prejudica comparações porque um único padrão
        # muito prevalente ofusca e engole pequenos detalhes raros (como cantos).
        return np.sqrt(((G - p) ** 2).sum(1))
    
    # A Distância Qui-Quadrado (Chi-Square) relativiza o erro: ela divide
    # a diferença ao quadrado pela soma (a-b)^2 / (a+b). 
    # Isso faz com que padrões raros (mas cruciais para identidade) pesem corretamente.
    t = ((G - p) ** 2) / (G + p + 1e-9)               
    return (t * w).sum(1) if w is not None else t.sum(1)

# =========================================================================
# 3. CENTROIDE VS. AMOSTRA (A CURA DO EFEITO SOPA)
# =========================================================================
def dist_classes(Fg, yg, nC, Fp, loo, clf, metrica, w=None):
    """
    PERGUNTA DA BANCA: O que é 'Centroide' e o que é 'Amostra (Nearest Neighbor)'?
    RESPOSTA: 
    - No modo 'Centroide' (Antigo), o sistema criava um único rosto genérico (Média/Sopa) 
      juntando todas as fotos da pessoa. Isso causava falsos positivos (como Gustavo passando por Rafaela).
    - No modo 'Amostra' (Novo), o sistema testa o rosto atual contra CADA UMA das fotos individuais 
      do banco separadamente. Ele busca o rosto isolado mais parecido, blindando contra sobreposições.
    """
    D = np.full((len(Fp), nC), np.inf)
    cont = np.bincount(yg, minlength=nC)
    idx = [np.where(yg == c)[0] for c in range(nC)]
    
    if clf == "centroide":
        S = np.zeros((nC, Fg.shape[1]))
        np.add.at(S, yg, Fg)
        C = S / cont[:, None]
        for k in range(len(Fp)):
            D[k] = dist_vec(Fp[k], C, metrica, w)
            if loo:
                c = yg[k]
                if cont[c] >= 2:
                    D[k, c] = dist_vec(Fp[k], ((S[c] - Fg[k]) / (cont[c] - 1))[None], metrica, w)[0]
                else:
                    D[k, c] = np.nan
    else:  # amostra mais próxima
        for k in range(len(Fp)):
            d = dist_vec(Fp[k], Fg, metrica, w)
            if loo:
                d[k] = np.inf
            for c in range(nC):
                D[k, c] = d[idx[c]].min()
            if loo and cont[yg[k]] < 2:
                D[k, yg[k]] = np.nan
    return D

def _margem_ok(Dm, margem):
    """O 2º colocado (outra PESSOA) precisa estar pelo menos `margem` (%) mais longe que o 1º."""
    if margem <= 0 or Dm.shape[1] < 2:
        return np.ones(len(Dm), bool)
    s = np.sort(Dm, axis=1)
    return s[:, 1] >= s[:, 0] * (1 + margem)

def pontuar(D, ci, loo, margem=0.0):
    """ci = índice da classe verdadeira (-1 = pessoa fora do banco)."""
    m = len(D)
    ar = np.arange(m)
    Dn = np.where(np.isnan(D), np.inf, D)
    pred, dmin = Dn.argmin(1), Dn.min(1)
    if loo:
        gen = ~np.isnan(D[ar, ci])
        Dimp = Dn.copy()
        Dimp[ar, ci] = np.inf
        imp = np.ones(m, bool)
    else:
        gen = ci >= 0
        Dimp = Dn
        imp = ci < 0
    ok = pred == ci
    s_g = np.where(ok & _margem_ok(Dn, margem), dmin, np.inf)[gen]   
    s_i = np.where(_margem_ok(Dimp, margem), Dimp.min(1), np.inf)[imp]  
    return dict(s_g=s_g, s_i=s_i, rank1=ok[gen].mean() if gen.any() else np.nan,
                imp_ident=Dimp.argmin(1)[imp], erro_ident=(pred[gen & ~ok], ci[gen & ~ok]),
                gen_min=dmin[gen], gen_ok=ok[gen],
                pred_gen=pred[gen], ci_gen=ci[gen], idx_gen=np.where(gen)[0])

# =========================================================================
# 4. GANGORRA DA SEGURANÇA (FAR / FRR / EER)
# =========================================================================
def curvas(s_g, s_i):
    """
    CONCEITOS:
    - FAR (False Acceptance): Taxa de impostores entrando (Limiar frouxo).
    - FRR (False Rejection): Taxa de donos sendo barrados (Limiar paranóico).
    - EER (Equal Error Rate): O ponto onde as duas curvas se cruzam perfeitamente.
      Avaliando o EER, nós retiramos a "adivinhação" da escolha do Limiar de 9.1 da porta.
    """
    fin = np.concatenate([s_g[np.isfinite(s_g)], s_i[np.isfinite(s_i)]])
    T = np.unique(fin)
    sg, si = np.sort(s_g), np.sort(s_i)
    far = np.searchsorted(si, T, side="right") / len(si)
    frr = 1 - np.searchsorted(sg, T, side="right") / len(sg)
    return T, far, frr

def resumo(T, far, frr, alvo):
    ok = np.where(far <= alvo)[0]
    if len(ok) == 0:
        return np.nan, np.nan
    j = ok.max()
    return frr[j], T[j]

def peso_celulas(F, y, nC):
    S = np.zeros((nC, F.shape[1]))
    np.add.at(S, y, F)
    C = S / np.bincount(y, minlength=nC)[:, None]
    acc, n = np.zeros(GRID * GRID), 0
    for k in range(len(F)):
        outros = [j for j in range(nC) if j != y[k]]
        d2 = (F[k] - C[outros]) ** 2
        acc += (d2.reshape(len(outros), GRID * GRID, -1).sum(2) / d2.sum(1, keepdims=True)).sum(0)
        n += len(outros)
    return (100 * acc / n).reshape(GRID, GRID)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", default="imagens_processadas")
    ap.add_argument("--teste", default=None, help="pasta com fotos de teste (outra sessão)")
    ap.add_argument("--saida", default=".")
    a = ap.parse_args()

    imgs, nomes, arqs = carregar(a.pasta)
    classes = sorted(set(nomes))
    if len(classes) < 2:
        raise SystemExit("Preciso de pelo menos 2 pessoas em " + a.pasta)
    cidx = {n: i for i, n in enumerate(classes)}
    yg = np.array([cidx[n] for n in nomes])
    nC = len(classes)
    
    cods = [codigos_mblbp(im) for im in imgs]
    
    resultados, Dmats = {}, {}
    for nome_v, cfg in VARIANTES.items():
        Fg = np.array([feature(c, cfg) for c in cods])
        w, nb = None, cfg["bins"]
        if cfg.get("pesos") == "firmware":
            w = np.repeat(PESOS_FW, nb)
            
        for clf in ("centroide", "amostra"):
            r = {}
            D = dist_classes(Fg, yg, nC, Fg, True, clf, cfg["dist"], w)
            r["loo"] = pontuar(D, yg, True)
            resultados[(nome_v, clf)] = r
            Dmats[(nome_v, clf)] = (D, None)

    # Construindo o texto de saída
    linhas_saida = []
    linhas_saida.append("\n" + "="*50)
    linhas_saida.append(" RESULTADOS DA AUDITORIA DE LIMIAR (FAR / FRR)")
    linhas_saida.append("="*50)
    
    for (nome_v, clf), r in resultados.items():
        s_g = r["loo"]["s_g"] # Distâncias dos Genuínos (Donos)
        s_i = r["loo"]["s_i"] # Distâncias dos Impostores
        
        T, far, frr = curvas(s_g, s_i)
        
        eer_idx = np.argmin(np.abs(far - frr))
        eer_val = (far[eer_idx] + frr[eer_idx]) / 2
        limiar_ideal = T[eer_idx]
        
        linhas_saida.append(f"\n[ {nome_v} | Modo: {clf.upper()} ]")
        linhas_saida.append(f" -> Taxa de Erro (EER): {eer_val*100:.2f}%")
        linhas_saida.append(f" -> LIMIAR MATEMÁTICO IDEAL: {limiar_ideal:.4f}")
 
    linhas_saida.append("\nAuditoria Estatística do Limiar Finalizada. Pronto para apresentar.")
    
    # Junta tudo em uma única string
    texto_final = "\n".join(linhas_saida)
    
    # 1. Imprime no terminal normalmente
    print(texto_final)
    
    # 2. Salva no arquivo de texto
    caminho_arquivo = os.path.join(a.saida, "data/resultados_limiar.txt")
    with open(caminho_arquivo, "w", encoding="utf-8") as f:
        f.write(texto_final)
        
    print(f"\n[+] Resultados salvos com sucesso em: {os.path.abspath(caminho_arquivo)}")

if __name__ == "__main__":
    main()