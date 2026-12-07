"""Publish the approved AF organic pilot and record Meta's results."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import argparse
import json
import os
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / 'campanhas/piloto_dezembro_2026.json'
LEDGER = ROOT / 'campanhas/piloto_dezembro_2026_registro.json'
ZONE = ZoneInfo('America/Sao_Paulo')
ACCOUNT = 'afcredito.valedoribeira'
REPOSITORY = 'felipeflorenciobr-jpg/afcredito-instagram-auto'
PAGES = 'https://felipeflorenciobr-jpg.github.io/afcredito-instagram-auto'
MEDIA_PREFIX = 'docs/media/piloto-dezembro-2026/'
FIRST = '2026-12-04'
LAST = '2026-12-31'
EXPECTED = {'FEED': 52, 'CAROUSEL': 3, 'REEL': 1, 'STORY': 28}
# Os dois horários de feed mudam só em 7/12 para distribuir os posts após a ativação.
ADJUSTED_FEED_SLOTS = {'2026-12-07': {'15:05': '10', '16:30': '14'}}


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def scheduled(item):
    return datetime.fromisoformat(item['at']).astimezone(ZONE)


def normalized(caption):
    return ' '.join((caption or '').split())


def validate():
    from PIL import Image

    plan = read(MANIFEST)
    items = plan['items']
    if plan['account'] != ACCOUNT or plan['timezone'] != ZONE.key:
        raise ValueError('Perfil ou fuso do piloto divergente.')
    if Counter(item['kind'] for item in items) != EXPECTED:
        raise ValueError('Total por formato divergente do piloto autorizado.')
    seen = set()
    used = set()
    daily = Counter()
    for item in items:
        date = scheduled(item)
        kind = item['kind']
        slot = date.strftime('%H:%M')
        is_story = kind == 'STORY'
        local_day = date.date().isoformat()
        expected_slots = {'18:14': '18'} if is_story else ADJUSTED_FEED_SLOTS.get(
            local_day, {'10:14': '10', '14:14': '14'}
        )
        if not FIRST <= local_day <= LAST or slot not in expected_slots:
            raise ValueError(f'Data ou horário inesperado em {item["id"]}.')
        if item['id'] != f'dec2026_{local_day}_{expected_slots[slot]}' or item['id'] in seen:
            raise ValueError('Identificador de publicação inválido ou repetido.')
        seen.add(item['id'])
        daily[local_day, is_story] += 1
        if bool(item['caption']) == is_story or len(item['caption']) > 2200:
            raise ValueError(f'Legenda inválida em {item["id"]}.')
        if len(item['media']) != (4 if kind == 'CAROUSEL' else 1):
            raise ValueError(f'Quantidade de arquivos inválida em {item["id"]}.')
        for media in item['media']:
            path = media['path']
            suffix = '.mp4' if kind == 'REEL' else '.jpg'
            if not re.fullmatch(re.escape(MEDIA_PREFIX) + r'[0-9a-z-]+' + re.escape(suffix), path) or path in used:
                raise ValueError(f'Arquivo fora do piloto ou repetido: {path}.')
            used.add(path)
            file = ROOT / path
            if sha256(file.read_bytes()).hexdigest() != media['sha256']:
                raise ValueError(f'Conteúdo do arquivo alterado: {path}.')
            if suffix == '.jpg':
                with Image.open(file) as image:
                    image.load()
                    if image.format != 'JPEG' or image.mode != 'RGB' or image.size != (1080, 1920 if is_story else 1350):
                        raise ValueError(f'Tamanho ou formato incorreto em {path}.')
    if len(daily) != 56 or any(total != (1 if is_story else 2) for (_, is_story), total in daily.items()):
        raise ValueError('Cada dia deve ter dois posts de feed e um Story.')
    print(f'CALENDARIO_VALIDADO: {len(items)} publicações e {len(used)} arquivos conferidos.', flush=True)
    return items


def project_revision():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()


def online_media(media, revision):
    path = media['path']
    candidates = (
        f'{PAGES}/{path.removeprefix("docs/")}?v={media["sha256"][:12]}',
        f'https://raw.githubusercontent.com/{REPOSITORY}/{revision}/{path}',
    )
    failures = []
    for url in candidates:
        try:
            req = Request(url, headers={'User-Agent': 'AF-Instagram-Piloto'})
            with urlopen(req, timeout=14) as response:
                if sha256(response.read()).hexdigest() == media['sha256']:
                    return url
                failures.append('conteúdo não corresponde')
        except OSError as exc:
            failures.append(str(exc))
    raise RuntimeError(f'Arquivo HTTPS indisponível ou divergente: {path} ({", ".join(failures)}).')


def authorized_account():
    import bot
    return bot.verify()


def existing_feed(ig_id, item, api):
    if item['kind'] == 'STORY':
        return None
    data = api(f'{ig_id}/media?fields=id,caption,timestamp,permalink&limit=22').get('data', [])
    expected = normalized(item['caption'])
    for media in data:
        stamp = datetime.fromisoformat(media['timestamp']).astimezone(ZONE)
        if stamp.date() == scheduled(item).date() and normalized(media.get('caption')) == expected:
            return media
    return None


def persist(history):
    temporary = LEDGER.with_suffix('.tmp')
    temporary.write_text(json.dumps(history, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(LEDGER)
    for args in (
        ('add', str(LEDGER.relative_to(ROOT))),
        ('commit', '-m', 'Registrar publicação do piloto Instagram AF'),
        ('push', 'origin', 'HEAD:main'),
    ):
        subprocess.run(['git', *args], check=True, cwd=ROOT)


def wait_for_container(api, container, attempts=15):
    for attempt in range(attempts):
        status = api(f'{container}?fields=status_code').get('status_code')
        if status == 'FINISHED':
            return
        if status in {'ERROR', 'EXPIRED'}:
            raise RuntimeError(f'A Meta recusou o contêiner: {status}.')
        if attempt + 1 < attempts:
            time.sleep(6)
    raise RuntimeError('A Meta não terminou de processar a mídia.')


def create_container(api, account, item, urls):
    endpoint = f'{account}/media'
    kind = item['kind']
    if kind == 'CAROUSEL':
        children = []
        for url in urls:
            child = api(endpoint, 'POST', {'image_url': url, 'is_carousel_item': 'true'})['id']
            wait_for_container(api, child)
            children.append(child)
        fields = {'media_type': 'CAROUSEL', 'children': ','.join(children), 'caption': item['caption']}
    elif kind == 'REEL':
        fields = {'media_type': 'REELS', 'video_url': urls[0], 'caption': item['caption'], 'share_to_feed': 'true'}
    elif kind == 'STORY':
        fields = {'media_type': 'STORIES', 'image_url': urls[0]}
    else:
        fields = {'image_url': urls[0], 'caption': item['caption']}
    container = api(endpoint, 'POST', fields)['id']
    wait_for_container(api, container)
    return container


def record_caption(api, history, item, media_id):
    state = history[item['id']]
    for count in range(4):
        try:
            result = api(f'{media_id}?fields=id,caption,permalink')
        except RuntimeError:
            result = {}
        link = result.get('permalink')
        if link and normalized(result.get('caption')) == normalized(item['caption']):
            state.update(caption_verified=True, permalink=link)
            persist(history)
            print(f'LEGENDA_CONFIRMADA: {media_id} {link}', flush=True)
            return
        if count < 3:
            time.sleep(4)
    state['caption_verified'] = False
    persist(history)
    raise RuntimeError(f'A publicação {media_id} existe, mas a legenda não foi confirmada. Não republicar.')


def publish(item, history, revision):
    import bot

    account = authorized_account()
    key = item['id']
    prior = existing_feed(account, item, bot.api)
    if prior:
        history[key] = {'status': 'published', 'id': prior['id'], 'caption_verified': True, 'timestamp': prior['timestamp']}
        if prior.get('permalink'):
            history[key]['permalink'] = prior['permalink']
        persist(history)
        print(f'Publicação já encontrada na Meta: {key}.')
        return
    urls = [online_media(media, revision) for media in item['media']]
    container = create_container(bot.api, account, item, urls)
    history[key] = {'status': 'publish_attempted', 'container_id': container, 'timestamp': datetime.now(ZONE).isoformat()}
    persist(history)
    response = bot.api(f'{account}/media_publish', 'POST', {'creation_id': container})
    media_id = response['id']
    history[key].update(status='published', id=media_id, timestamp=datetime.now(ZONE).isoformat())
    persist(history)
    print(f'PUBLICADO: {key} {media_id}', flush=True)
    if item['kind'] != 'STORY':
        record_caption(bot.api, history, item, media_id)


def preflight(items):
    from bot import api

    account = authorized_account()
    if os.getenv('PUBLISH_ENABLED') != 'true':
        raise RuntimeError('A variável PUBLISH_ENABLED não está habilitada.')
    recent = api(f'{account}/media?fields=id,timestamp&limit=22').get('data', [])
    since = datetime.fromisoformat('2026-12-01T00:00:00-03:00')
    december = sum(datetime.fromisoformat(m['timestamp']) >= since for m in recent)
    print(f'META_OK: perfil correto. Publicações de feed já visíveis em dezembro: {december}.')
    revision = project_revision()
    media = [entry for item in items for entry in item['media']]
    # The push and the independent Pages deployment can finish in either order.
    for attempt in range(4):
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda entry: online_media(entry, revision), media))
            break
        except RuntimeError:
            if attempt == 3:
                raise
            time.sleep(12)
    print(f'MIDIAS_OK: {len(media)} arquivos públicos conferidos.', flush=True)

    samples = {kind: next(item for item in items if item['kind'] == kind) for kind in EXPECTED}

    def sample_container(item):
        urls = [online_media(entry, revision) for entry in item['media']]
        create_container(api, account, item, urls)
        print(f'FORMATO_ACEITO_PELA_META: {item["kind"]}. Contêiner de teste, nenhuma publicação enviada.', flush=True)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(sample_container, samples.values()))


def eligible(items, history, clock):
    return [
        item for item in items
        if item['id'] not in history and scheduled(item).date() == clock.date()
        and timedelta(0) <= clock - scheduled(item) <= timedelta(minutes=110)
    ]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('validate', 'check', 'publish', 'recover'))
    parser.add_argument('--post-id')
    args = parser.parse_args()
    mode = args.mode
    items = validate()
    if mode == 'check':
        preflight(items)
    if mode not in ('publish', 'recover'):
        return
    if os.getenv('GITHUB_REF') != 'refs/heads/main' or os.getenv('PUBLISH_ENABLED') != 'true':
        raise RuntimeError('Publicação bloqueada pelas configurações do repositório.')
    history = read(LEDGER) if LEDGER.exists() else {}
    clock = datetime.now(ZONE)
    due = eligible(items, history, clock)
    if mode == 'recover':
        item = next((item for item in items if item['id'] == args.post_id), None)
        if item is None or scheduled(item).date() != clock.date() or scheduled(item) > clock:
            raise RuntimeError('Informe uma publicação do calendário que já venceu hoje.')
        key = item['id']
        if key in history:
            print(f'Recuperação ignorada porque já consta no registro: {key} {history[key]["status"]}.', flush=True)
            return
        due = [item]
    if not due:
        print('Nenhuma publicação elegível neste horário.', flush=True)
    for item in due:
        publish(item, history, project_revision())


if __name__ == '__main__':
    main()
