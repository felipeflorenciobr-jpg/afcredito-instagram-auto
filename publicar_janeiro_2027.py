"""Fila de consórcios de janeiro de 2027. Reutiliza o cliente Meta e a trava do piloto AF."""
from datetime import datetime
from hashlib import sha256
import argparse
import os
from PIL import Image
import publicar_piloto_dezembro as af

BASE = af.ROOT / "campanhas/janeiro_2027"
af.LEDGER = BASE / "registro.json"
PREFIX = "docs/media/consorcios-janeiro-2027/"
SLOTS = {"10:14": {"REEL"}, "12:14": {"CAROUSEL"}, "15:14": {"FEED"},
         "18:14": {"STORY"}, "20:14": {"REEL"}}
TAG = "afcredito.valedoribeira"
FIRST, LAST = "2027-01-02", "2027-01-31"


def validate():
    items = []
    ids = set()
    hashes = set()
    for path in sorted(BASE.glob("2027-01-*.json")):
        plan = af.read(path)
        if plan.get("account") != TAG or plan.get("timezone") != af.ZONE.key:
            raise ValueError("Perfil ou fuso incorreto.")
        if len(plan["items"]) != len(SLOTS):
            raise ValueError("O dia deve ter cinco peças de consórcio.")
        for row in plan["items"]:
            tm = af.scheduled(row)
            date = tm.date().isoformat()
            slot = tm.strftime("%H:%M")
            key = f"jan2027_{date}_{slot[:2]}"
            kind = row["kind"]
            if (not FIRST <= date <= LAST or date != path.stem or tm.isoformat() != row["at"]
                    or tm.second or tm.microsecond or kind not in SLOTS.get(slot, set())
                    or row["id"] != key or key in ids):
                raise ValueError("Lote, data, horário ou formato inválido.")
            ids.add(key)
            if row.get("approved") is not True or plan.get("campaign") != "consorcios":
                raise ValueError("Somente peças liberadas podem entrar na fila de publicação.")
            caption = row["caption"]
            if "consignado" in str(caption).lower() or "empréstimo" in str(caption).lower():
                raise ValueError("A fila é exclusiva de consórcios.")
            if not isinstance(caption, str) or bool(caption.strip()) == (kind == "STORY") or len(caption) > 2200:
                raise ValueError(f"Legenda incorreta em {key}")
            if len(row["media"]) != (5 if kind == "CAROUSEL" else 1):
                raise ValueError(f"Quantidade de mídias incorreta em {key}")
            for index, media in enumerate(row["media"], start=1):
                ext = "mp4" if kind == "REEL" else "jpg"
                filename = f"{PREFIX}{date}-{slot[:2]}-{index:02d}.{ext}"
                file = af.ROOT / filename
                if media["path"] != filename or not file.is_file() or file.is_symlink():
                    raise ValueError(f"Mídia inesperada em {key}")
                digest = sha256(file.read_bytes()).hexdigest()
                if digest != media["sha256"] or digest in hashes:
                    raise ValueError(f"Mídia alterada ou já usada em {key}")
                hashes.add(digest)
                if ext == "jpg":
                    with Image.open(file) as im:
                        im.load()
                        if im.format != "JPEG" or im.mode != "RGB" or im.size != (1080, 1920 if kind == "STORY" else 1350):
                            raise ValueError(f"Imagem inválida em {key}")
                else:
                    with file.open("rb") as stream:
                        if stream.read(12)[4:8] != b"ftyp":
                            raise ValueError(f"Vídeo inválido em {key}")
            items.append(row)
    print(f"FILA_OK: {len(items)} peças e {len(hashes)} mídias conferidas.", flush=True)
    return items


def history():
    return af.read(af.LEDGER) if af.LEDGER.exists() else {}


def execute(mode):
    now = datetime.now(af.ZONE)
    if mode == "publish" and not FIRST <= now.date().isoformat() <= LAST:
        print("Fora de janeiro autorizado.")
        return
    items = validate()
    if mode == "validate":
        return
    if os.environ.get("GITHUB_REF") != "refs/heads/main" or os.environ.get("GITHUB_REPOSITORY") != af.REPOSITORY:
        raise RuntimeError("Execução fora da origem autorizada.")
    posted = history()
    due = af.eligible(items, posted, now)
    if mode == "publish":
        if os.environ.get("GITHUB_EVENT_NAME") not in {"schedule", "workflow_dispatch"}:
            raise RuntimeError("Evento incorreto.")
        if not due:
            print("Sem peça liberada no horário ou já registrada.")
            return
        if os.environ.get("PUBLISH_ENABLED") != "true":
            raise RuntimeError("Publicação desabilitada no repositório.")
        if len(due) != 1:
            raise RuntimeError("Conflito de horários.")
        selected = os.environ.get("POST_ID", "")
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and due[0]["id"] != selected:
            raise RuntimeError("Informe o ID elegível da fila para recuperar a publicação.")
        af.publish(due[0], posted, af.project_revision())
        return
    import bot
    account = af.authorized_account()
    bot.api(f"{account}/media?fields=id,timestamp&limit=1")
    print("META_OK: conta e leitura de mídia verificadas.", flush=True)
    if os.environ.get("PUBLISH_ENABLED") != "true":
        raise RuntimeError("Publicação desabilitada no repositório.")
    revision = af.project_revision()
    for item in items:
        if item["id"] in posted or af.scheduled(item).date() < now.date():
            continue
        if (af.scheduled(item).date() - now.date()).days > 1:
            continue
        urls = [af.online_media(entry, revision) for entry in item["media"]]
        af.create_container(bot.api, account, item, urls)
        print(f"PREVIA_OK: {item['id']} sem publicar.", flush=True)
    print("CHECAGEM_OK: nenhuma publicação enviada.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["validate", "check", "publish"])
    execute(parser.parse_args().mode)
