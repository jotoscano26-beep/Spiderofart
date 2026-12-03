#!/usr/bin/env python3
"""validar_pipeline.py — portao unico do pipeline.json (dono: tecedora).

Roda ANTES de cada push e recusa o registro inteiro se qualquer invariante
do contrato estiver furada. Nao e JSON Schema generico: sao as regras que
custaram token para descobrir (cache stale, container expirado, duplicata).

Uso:  python validar_pipeline.py [caminho/pipeline.json]
Saida: lista de erros "id#versao: regra"; exit 1 se houver qualquer um.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

PROJ = Path(__file__).resolve().parent
STATUS = {"novo", "editado", "hospedado", "publicado", "erro", "arquivado"}
FASES = {"drive", "media", "render", "upload", "hash", "container", "publish", "limite"}
DONO_DA_FASE = {"drive": "pavao", "media": "pavao", "render": "pavao",
                "upload": "tecedora", "hash": "tecedora",
                "container": "saltadora", "publish": "saltadora", "limite": "saltadora"}
TIPO = {"feed": "IMAGE", "story": "STORIES", "reel": "REELS", "carrossel": "CAROUSEL"}
RAW = "https://raw.githubusercontent.com/"
MAX_BYTES = 8 * 1024 * 1024
JANELA_CONTAINER = timedelta(hours=24)
PURGA = timedelta(hours=48)


def _dt(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


def _aspecto(dim: str) -> float | None:
    m = re.fullmatch(r"(\d{3,4})x(\d{3,4})", dim or "")
    if not m:
        return None
    l, a = int(m.group(1)), int(m.group(2))
    return l / a if a else None


def validar(doc: dict, agora: datetime | None = None) -> list[str]:
    agora = agora or datetime.now().astimezone()
    e: list[str] = []
    if doc.get("schema") != 1:
        e.append("raiz: schema != 1")
    if not isinstance(doc.get("rev"), int):
        e.append("raiz: rev ausente")
    ur = doc.get("ultimo_run")
    cfg = doc.get("config")
    if not isinstance(cfg, dict):
        e.append("raiz: config ausente")
    
    # 1-3 posts/dia limit protection
    publicados = [it for it in itens if it.get("status") == "publicado"]
    recentes = [it for it in publicados if _dt(it.get("publicado_em")) and _dt(it.get("publicado_em")) > agora - timedelta(hours=24)]
    if len(recentes) > 3:
        e.append(f"PROTECAO_DAILY_LIMIT: {len(recentes)} posts nas ultimas 24h (maximo 3)")
    
    if not isinstance(ur, dict):
        e.append("raiz: ultimo_run ausente (sem ele nao existe deteccao de cron travado)")
    else:
        for bot in ("pavao", "tecedora", "saltadora"):
            v = ur.get(bot)
            if v is not None and not _dt(v):
                e.append(f"raiz: ultimo_run.{bot} nao e data ISO")
            elif _dt(v) and _dt(v) > agora:
                e.append(f"raiz: ultimo_run.{bot} no futuro")
    itens = doc.get("itens")
    if not isinstance(itens, list):
        return e + ["raiz: itens nao e lista"]

    vistos: set[tuple[str, int]] = set()
    filhos: dict[str, set[int]] = {}

    for it in itens:
        pid = f"{it.get('id')}#v{it.get('versao')}"
        st = it.get("status")
        if st not in STATUS:
            e.append(f"{pid}: status invalido {st!r}")

        criado, atual = _dt(it.get("criado_em")), _dt(it.get("atualizado_em"))
        if not criado:
            e.append(f"{pid}: criado_em ausente (gravado no 'novo', nunca reescrito)")
        elif atual and criado > atual:
            e.append(f"{pid}: criado_em posterior a atualizado_em")

        chave = (str(it.get("id")), int(it.get("versao") or 0))
        if chave in vistos:
            e.append(f"{pid}: registro duplicado (id+versao)")
        vistos.add(chave)

        # --- pavao: o que precisa existir a partir de 'editado' -----------
        if st in {"editado", "hospedado", "publicado", "arquivado"}:
            nome = it.get("nome_arquivo") or ""
            if not re.fullmatch(r"peca-[a-z0-9-]+-v\d+\.(jpg|mp4)", nome):
                e.append(f"{pid}: nome_arquivo fora do padrao versionado")
            elif not nome.startswith(f"peca-{it.get('id')}-v"):
                e.append(f"{pid}: nome_arquivo nao casa com id/versao")
            if it.get("mime") not in {"image/jpeg", "video/mp4"}:
                e.append(f"{pid}: mime invalido (PNG nunca entra)")
            if not re.fullmatch(r"[a-f0-9]{64}", it.get("sha256") or ""):
                e.append(f"{pid}: sha256 ausente/invalido")
            b = it.get("bytes")
            if not isinstance(b, int) or not (0 < b <= MAX_BYTES):
                e.append(f"{pid}: bytes ausente ou > 8MB")
            if len(it.get("legenda") or "") > 2200:
                e.append(f"{pid}: legenda > 2200 chars")
            asp = _aspecto(it.get("dimensoes") or "")
            if asp is None:
                e.append(f"{pid}: dimensoes invalidas (esperado WxH final)")
            elif it.get("formato") in {"story", "reel"} and abs(asp - 9 / 16) > 0.02:
                e.append(f"{pid}: {it.get('formato')} exige 9:16, veio {it.get('dimensoes')}")
            elif it.get("formato") == "feed" and not (0.79 <= asp <= 1.92):
                e.append(f"{pid}: feed fora de 4:5..1.91:1 ({it.get('dimensoes')})")
            if it.get("formato") == "reel":
                d = it.get("duracao_seg")
                if not isinstance(d, (int, float)) or not (3 <= d <= 900):
                    e.append(f"{pid}: reel exige duracao_seg entre 3s e 900s")

        # --- carrossel: grupo/ordem obrigatorios ---------------------------
        if it.get("tipo_midia") == "CAROUSEL" or it.get("formato") == "carrossel":
            g, o, t = it.get("grupo_id"), it.get("ordem"), it.get("total_filhos")
            if not g or not isinstance(o, int) or not isinstance(t, int):
                e.append(f"{pid}: CAROUSEL exige grupo_id + ordem + total_filhos")
            else:
                if not (2 <= t <= 10):
                    e.append(f"{pid}: total_filhos fora de 2..10")
                filhos.setdefault(g, set()).add(o)
                if o != 1 and it.get("legenda"):
                    e.append(f"{pid}: legenda so no ordem=1")
                if o == 1 and not it.get("legenda"):
                    e.append(f"{pid}: ordem=1 sem legenda")

        # --- tecedora: hospedagem so com hash conferido -------------------
        url = it.get("url_gh")
        if st in {"novo", "editado", "erro"} and url:
            e.append(f"{pid}: url_gh preenchida em status {st} (proibido)")
        if st in {"hospedado", "publicado", "arquivado"}:
            nome = it.get("nome_arquivo") or ""
            if not url or not url.startswith(RAW) or not url.endswith("/" + nome):
                e.append(f"{pid}: url_gh nao e raw do binario versionado")
            if it.get("nome_gh") != f"vitrine/{nome}":
                e.append(f"{pid}: nome_gh deve ser vitrine/{nome}")
            if it.get("sha256_servido") != it.get("sha256"):
                e.append(f"{pid}: sha256_servido != sha256 (CDN nao confirmado)")
            if not _dt(it.get("hospedado_em")):
                e.append(f"{pid}: hospedado_em ausente")

        # --- saltadora: publicacao e container ----------------------------
        cid, criado = it.get("ig_container_id"), _dt(it.get("container_criado_em"))
        if st == "publicado":
            if not it.get("ig_media_id"):
                e.append(f"{pid}: publicado sem ig_media_id")
            if cid:
                e.append(f"{pid}: publicado deve anular ig_container_id")
            if not _dt(it.get("publicado_em")):
                e.append(f"{pid}: publicado sem publicado_em")
        if st == "arquivado":
            if not _dt(it.get("removido_em")):
                e.append(f"{pid}: arquivado sem removido_em")
            if not _dt(it.get("publicado_em")):
                e.append(f"{pid}: arquivado sem publicado_em")
        if cid and criado and agora - criado > JANELA_CONTAINER:
            e.append(f"{pid}: container com mais de 24h — expirado, recriar")
        if cid and st not in {"hospedado", "erro"}:
            e.append(f"{pid}: ig_container_id vivo em status {st}")
        t = it.get("tentativas")
        if not isinstance(t, int) or not (0 <= t <= 3):
            e.append(f"{pid}: tentativas deve ser 0..3")

        if st == "erro":
            if not it.get("erro"):
                e.append(f"{pid}: status erro sem mensagem em 'erro'")
            ea = it.get("erro_api")
            if ea is not None and not isinstance(ea, dict):
                e.append(f"{pid}: erro_api deve ser objeto {code,subcode,message,fase}")
            elif isinstance(ea, dict):
                fase = ea.get("fase")
                if fase is not None and fase not in FASES:
                    e.append(f"{pid}: erro_api.fase {fase!r} nao roteia para dono nenhum")

    for g, ordens in filhos.items():
        esperado = max(ordens) if ordens else 0
        if ordens and set(range(1, esperado + 1)) - ordens:
            e.append(f"grupo {g}: buraco na numeracao das ordens {sorted(ordens)}")
    return e


def stalls(doc: dict, agora: datetime | None = None) -> list[str]:
    """Dead-man's switch derivado: bot travado nao gera erro, gera silencio.

    Regra da aranha-mae: peca parada 24h no status do dono = dono travado.
    """
    agora = agora or datetime.now().astimezone()
    ur = doc.get("ultimo_run") or {}
    out: list[str] = []
    for bot, limite in (("pavao", 26), ("tecedora", 26), ("saltadora", 26)):
        t = _dt(ur.get(bot))
        if t is None:
            out.append(f"{bot}: nunca rodou (ultimo_run vazio)")
        elif agora - t > timedelta(hours=limite):
            horas = (agora - t).total_seconds() / 3600
            out.append(f"{bot}: ultimo run ha {horas:.1f}h (limite {limite}h)")
    dono_do_status = {"novo": "pavao", "editado": "tecedora", "hospedado": "saltadora"}
    for it in doc.get("itens", []):
        st = it.get("status")
        if st in dono_do_status:
            ref = _dt(it.get("criado_em") if st == "novo" else
                      it.get("hospedado_em") if st == "hospedado" else it.get("atualizado_em"))
            if ref and agora - ref > timedelta(hours=24):
                out.append(f"{it.get('id')}#v{it.get('versao')}: {st} parado ha "
                           f"{(agora-ref).total_seconds()/3600:.1f}h -> {dono_do_status[st]}")
    return out


def main(argv: list[str]) -> int:
    alvo = Path(argv[1]) if len(argv) > 1 else PROJ / "pipeline.json"
    doc = json.loads(alvo.read_text(encoding="utf-8"))
    if "--stalls" in argv:
        achados = stalls(doc)
        print("\n".join(achados) if achados else "nenhum stall")
        return 1 if achados else 0
    erros = validar(doc)
    if erros:
        print(f"RECUSADO {alvo.name}: {len(erros)} violacao(oes)")
        for x in erros:
            print("  -", x)
        return 1
    print(f"OK {alvo.name}: {len(doc.get('itens', []))} registro(s), rev {doc.get('rev')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
