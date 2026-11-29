import os
import re
import json
import asyncio
import hashlib
from pathlib import Path
from dotenv import load_dotenv
from urllib.parse import quote
import aiohttp

from fastapi import FastAPI, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse, FileResponse, RedirectResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

import spotipy
from spotipy.oauth2 import SpotifyClientCredentials
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo, KeyboardButton, ReplyKeyboardMarkup

load_dotenv()

SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ADMIN_ID = os.getenv("ADMIN_ID")
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://music-bot-app.nurl.pw")
API_PUBLIC = os.getenv("API_URL", WEBAPP_URL)

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "mini_app"
DOWNLOAD_DIR = BASE_DIR / "downloads"
COVERS_DIR = BASE_DIR / "covers_cache"
STREAM_DIR = BASE_DIR / "stream_cache"
PLAYLISTS_FILE = BASE_DIR / "playlists.json"

DOWNLOAD_DIR.mkdir(exist_ok=True)
COVERS_DIR.mkdir(exist_ok=True)
STREAM_DIR.mkdir(exist_ok=True)

YTDLP = "/root/music-finder-bot/.venv/bin/yt-dlp"

sp = spotipy.Spotify(auth_manager=SpotifyClientCredentials(
    client_id=SPOTIFY_CLIENT_ID, client_secret=SPOTIFY_CLIENT_SECRET))

app = FastAPI(title="Music Finder Bot")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

def load_playlists():
    if PLAYLISTS_FILE.exists():
        with open(PLAYLISTS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_playlists(data):
    with open(PLAYLISTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

@app.middleware("http")
async def security_mw(request, call_next):
    p = request.url.path
    if any(x in p for x in ["/etc/", "/proc/", "/dev/", "/root/", "%2e%2e", "%2f"]):
        return PlainTextResponse("Not Found", status_code=404)
    return await call_next(request)

@app.get("/", response_class=HTMLResponse)
async def read_root():
    f = STATIC_DIR / "index.html"
    return f.read_text(encoding="utf-8") if f.exists() else HTMLResponse("<h1>Not found</h1>", status_code=404)

@app.get("/api/health")
async def health():
    return {"status": "ok"}

@app.get("/api/playlists")
async def get_playlists(user_id: str = Query(...)):
    return load_playlists().get(str(user_id), {})


@app.post("/api/add_to_playlist")
async def add_to_playlist(request: Request):
    """Добавить трек в плейлист"""
    try:
        body = await request.json()
        user_id = str(body.get("user_id", "")).strip()
        playlist = str(body.get("playlist", "")).strip()
        name = str(body.get("name", "")).strip()
        cover_url = str(body.get("cover_url", "")).strip()

        if not user_id or not playlist or not name:
            return {"ok": False, "error": "Missing fields"}

        data = load_playlists()
        if user_id not in data:
            data[user_id] = {}
        if playlist not in data[user_id]:
            data[user_id][playlist] = []

        # Проверка на дубликат
        for t in data[user_id][playlist]:
            if t.get("name", "").strip() == name:
                return {"ok": True, "message": "Уже добавлен", "duplicate": True}

        data[user_id][playlist].append({
            "name": name,
            "cover_url": cover_url
        })
        save_playlists(data)
        return {"ok": True, "message": "Добавлено в " + playlist}
    except Exception as e:
        print(f"❌ add_to_playlist error: {e}")
        return {"ok": False, "error": str(e)}


@app.get("/api/user_playlists")
async def user_playlists(user_id: str = Query(...)):
    """Список плейлистов пользователя для выбора"""
    data = load_playlists()
    user_id = str(user_id).strip()
    if user_id not in data:
        return {"playlists": []}
    return {"playlists": list(data[user_id].keys())}


@app.get("/api/search")
async def api_search(q: str = Query(...), offset: int = Query(0)):
    """Поиск треков через Spotify API (используем spotipy)"""
    if not q.strip():
        return {"tracks": []}
    try:
        # Используем spotipy напрямую (он работает с limit=5)
        def _search():
            return sp.search(q=q.strip(), limit=10, offset=int(offset), type='track')
        
        results = await asyncio.to_thread(_search)
        
        tracks = []
        for item in results.get("tracks", {}).get("items", []):
            tracks.append({
                "name": f"{item['artists'][0]['name']} - {item['name']}",
                "artist": item["artists"][0]["name"],
                "cover": item["album"]["images"][0]["url"] if item.get("album", {}).get("images") else ""
            })
        
        return {"tracks": tracks}
    except Exception as e:
        print(f"❌ Search error: {e}")
        import traceback
        traceback.print_exc()
        return {"tracks": [], "error": str(e)}


async def api_search(q: str = Query(...), offset: int = Query(0)):
    from urllib.parse import urlencode
    if not q.strip():
        return {"tracks": []}
    try:
        async with aiohttp.ClientSession() as session:
            # Получаем токен
            auth = aiohttp.BasicAuth(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET)
            async with session.post(
                "https://accounts.spotify.com/api/token",
                data={"grant_type": "client_credentials"},
                auth=auth
            ) as r:
                token_data = await r.json()
                token = token_data.get("access_token")
            
            if not token:
                return {"tracks": [], "error": "No token"}
            
            # Формируем URL вручную
            params = {
                "q": q.strip(),
                "type": "track",
                "limit": "20",
                "offset": str(int(offset)),
                "market": "US"
            }
            url = f"https://api.spotify.com/v1/search?{urlencode(params)}"
            headers = {"Authorization": f"Bearer {token}"}
            
            async with session.get(url, headers=headers) as r:
                if r.status != 200:
                    error_text = await r.text()
                    print(f"❌ Spotify {r.status}: {error_text}")
                    return {"tracks": [], "error": f"Spotify {r.status}: {error_text}"}
                data = await r.json()
        
        tracks = data.get("tracks", {}).get("items", [])
        out = []
        for it in tracks:
            out.append({
                "name": f"{it['artists'][0]['name']} - {it['name']}",
                "artist": it["artists"][0]["name"],
                "cover": it["album"]["images"][0]["url"] if it.get("album", {}).get("images") else ""
            })
        return {"tracks": out}
    except Exception as e:
        print(f"❌ Exception: {e}")
        import traceback
        traceback.print_exc()
        return {"tracks": [], "error": str(e)}


async def api_search(q: str = Query(...), offset: int = Query(0)):
    print(f"🔍 Search: q={q}, offset={offset}")
    if not q.strip():
        return {"tracks": []}
    try:
        async with aiohttp.ClientSession() as session:
            auth = aiohttp.BasicAuth(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET)
            async with session.post(
                "https://accounts.spotify.com/api/token",
                data={"grant_type": "client_credentials"},
                auth=auth
            ) as r:
                token_data = await r.json()
                token = token_data.get("access_token")
                print(f"🔑 Token status: {r.status}, got token: {bool(token)}")
            
            if not token:
                return {"tracks": [], "error": "No token"}
            
            params = {
                "q": q.strip(),
                "type": "track",
                "limit": "20",
                "offset": str(int(offset)),
                "market": "US"
            }
            headers = {"Authorization": f"Bearer {token}"}
            print(f"📡 Spotify request: {params}")
            
            async with session.get(
                "https://api.spotify.com/v1/search",
                params=params,
                headers=headers
            ) as r:
                print(f"📥 Spotify response: {r.status}")
                if r.status != 200:
                    error_text = await r.text()
                    print(f"❌ Spotify error: {error_text}")
                    return {"tracks": [], "error": f"Spotify {r.status}: {error_text}"}
                data = await r.json()
        
        tracks = data.get("tracks", {}).get("items", [])
        print(f"✅ Found {len(tracks)} tracks")
        
        out = []
        for it in tracks:
            out.append({
                "name": f"{it['artists'][0]['name']} - {it['name']}",
                "artist": it["artists"][0]["name"],
                "cover": it["album"]["images"][0]["url"] if it.get("album", {}).get("images") else ""
            })
        return {"tracks": out}
    except Exception as e:
        print(f"❌ Exception: {e}")
        import traceback
        traceback.print_exc()
        return {"tracks": [], "error": str(e)}


async def api_search(q: str = Query(...), offset: int = Query(0)):
    if not q.strip():
        return {"tracks": []}
    try:
        # Прямой запрос к Spotify API через aiohttp (без spotipy)
        async with aiohttp.ClientSession() as session:
            # Получаем токен
            auth = aiohttp.BasicAuth(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET)
            async with session.post(
                "https://accounts.spotify.com/api/token",
                data={"grant_type": "client_credentials"},
                auth=auth
            ) as r:
                token_data = await r.json()
                token = token_data["access_token"]

            # Ищем треки
            params = {"q": q.strip(), "type": "track", "limit": 20, "offset": int(offset)}
            headers = {"Authorization": f"Bearer {token}"}
            async with session.get(
                "https://api.spotify.com/v1/search",
                params=params,
                headers=headers
            ) as r:
                data = await r.json()

        out = []
        for it in data.get("tracks", {}).get("items", []):
            out.append({
                "name": f"{it['artists'][0]['name']} - {it['name']}",
                "artist": it["artists"][0]["name"],
                "cover": it["album"]["images"][0]["url"] if it.get("album", {}).get("images") else ""
            })
        return {"tracks": out}
    except Exception as e:
        return {"tracks": [], "error": str(e)}

@app.get("/api/cover")
async def cover_proxy(url: str = Query(...)):
    if not url.startswith("http"):
        return RedirectResponse("https://via.placeholder.com/50x50/ff2d55/ffffff?text=%E2%99%AA")
    key = hashlib.md5(url.encode()).hexdigest()
    path = COVERS_DIR / key
    if not path.exists():
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://open.spotify.com/"},
                                 timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status != 200:
                        raise Exception(f"HTTP {r.status}")
                    path.write_bytes(await r.read())
        except Exception as e:
            print(f"cover err: {e}")
            return RedirectResponse(url)
    head = path.read_bytes()[:4]
    ctype = "image/png" if head[:3] == b"\x89PN" else "image/jpeg" if head[:2] == b"\xff\xd8" else "image/webp" if head[:4] == b"RIFF" else "image/jpeg"
    return FileResponse(path, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})

async def search_youtube_api(query):
    if not YOUTUBE_API_KEY:
        return None, None
    url = f"https://www.googleapis.com/youtube/v3/search?part=snippet&type=video&maxResults=1&q={quote(query)}&key={YOUTUBE_API_KEY}"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url) as r:
                if r.status == 200:
                    data = await r.json()
                    if data.get("items"):
                        vid = data["items"][0]["id"]["videoId"]
                        thumb = data["items"][0]["snippet"]["thumbnails"]["high"]["url"]
                        return f"https://www.youtube.com/watch?v={vid}", thumb
    except Exception as e:
        print(f"yt api err: {e}")
    return None, None

async def download_mp3(youtube_url, nice_name=""):
    match = re.search(r"(?:v=|/)([0-9A-Za-z_-]{11})", youtube_url)
    if not match:
        raise Exception(f"Bad URL: {youtube_url}")
    vid = match.group(1)
    if nice_name:
        safe = re.sub(r'[<>:"/\\|?*]', "", nice_name)[:80].strip()
        filename = DOWNLOAD_DIR / f"{safe}.mp3"
    else:
        filename = DOWNLOAD_DIR / f"{vid}.mp3"
    cmd = [YTDLP, "--extract-audio", "--audio-format", "mp3", "--audio-quality", "0",
           "--no-playlist", "--extractor-args", "youtube:player_client=android",
           "--max-filesize", "50M", "-o", str(filename), youtube_url]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
    except asyncio.TimeoutError:
        proc.kill(); raise Exception("Timeout 120s")
    if proc.returncode != 0:
        raise Exception(stderr.decode("utf-8", "ignore")[:200])
    if not filename.exists():
        raise Exception("File not created")
    return str(filename)

@app.post("/api/search_download")
async def search_download(request: Request):
    body = await request.json()
    query = (body.get("query") or "").strip()
    cover = body.get("cover") or ""
    if not query:
        return {"error": "empty"}
    try:
        yt_url, _ = await search_youtube_api(query)
        if not yt_url:
            return {"error": "not found"}
        fn = await download_mp3(yt_url, query)
        last_track["mini_app"] = {"name": query, "cover_url": cover}
        return {"url": f"{API_PUBLIC}/api/file/{hashlib.md5(query.encode()).hexdigest()}", "filename": os.path.basename(fn)}
    except Exception as e:
        return {"error": str(e)}

@app.get("/api/file/{key}")
async def serve_cached(key: str):
    p = STREAM_DIR / key
    if p.exists():
        return FileResponse(p, media_type="audio/mpeg", headers={"Accept-Ranges": "bytes"})
    return PlainTextResponse("Not found", status_code=404)

@app.get("/api/stream")
async def stream_by_name(name: str = Query(...)):
    key = hashlib.md5(name.encode()).hexdigest()
    cached = STREAM_DIR / key
    if cached.exists():
        return FileResponse(cached, media_type="audio/mpeg", headers={"Accept-Ranges": "bytes"})
    try:
        yt_url, _ = await search_youtube_api(name)
        if not yt_url:
            return PlainTextResponse("Not found", status_code=404)
        fn = await download_mp3(yt_url)
        os.replace(fn, cached)
        return FileResponse(cached, media_type="audio/mpeg", headers={"Accept-Ranges": "bytes"})
    except Exception as e:
        print(f"stream err: {e}")
        return PlainTextResponse("Error", status_code=500)

dp = Dispatcher()
bot = None
last_track = {}

LANGUAGES = {
    "ru": {"welcome": "Привет, {name}! Я бот для поиска и скачивания музыки.",
           "search_prompt": "Отправьте мне название трека или исполнителя, и я найду MP3 файл.",
           "open_app": "🎵 Открыть приложение", "choose_lang": "Выберите язык / Choose language:",
           "lang_set_ru": "✅ Язык изменён на русский", "lang_set_en": "✅ Language set to English",
           "searching": "🔍 Ищу: {query}", "downloading": "⬇️ Скачиваю...", "done": "✅ Готово!",
           "not_found": "❌ Трек не найден.", "error": "⚠️ Ошибка: {e}",
           "too_big": "❌ Файл слишком большой (>50 МБ).", "add_to_playlist": "➕ В плейлист",
           "select_playlist": "Выберите плейлист", "create_playlist_first": "Сначала создайте плейлист: /new Название",
           "added_to_playlist": "Добавлено в «{name}»", "no_track": "Сначала скачайте трек!",
           "playlist_not_found": "Плейлист не найден", "already_in_playlist": "Уже есть в этом плейлисте",
           "unknown_track": "Неизвестный трек"},
    "en": {"welcome": "Hi, {name}! I am a music search and download bot.",
           "search_prompt": "Send me a track or artist name, and I will find an MP3 file.",
           "open_app": "🎵 Open App", "choose_lang": "Choose language / Выберите язык:",
           "lang_set_ru": "✅ Язык изменён на русский", "lang_set_en": "✅ Language set to English",
           "searching": "🔍 Searching: {query}", "downloading": "⬇️ Downloading...", "done": "✅ Done!",
           "not_found": "❌ Track not found.", "error": "⚠️ Error: {e}",
           "too_big": "❌ File is too big (>50 MB).", "add_to_playlist": "➕ To playlist",
           "select_playlist": "Select a playlist", "create_playlist_first": "First create a playlist: /new Name",
           "added_to_playlist": "Added to «{name}»", "no_track": "Download a track first!",
           "playlist_not_found": "Playlist not found", "already_in_playlist": "Already in this playlist",
           "unknown_track": "Unknown track"},
}
user_languages = {}

def get_lang(uid): return user_languages.get(str(uid), "ru")
def get_text(uid, key, **kw):
    t = LANGUAGES[get_lang(uid)].get(key, key)
    try: return t.format(**kw)
    except: return t

def search_spotify(query):
    try:
        res = sp.search(q=query, limit=1, type="track")
        if res["tracks"]["items"]:
            tr = res["tracks"]["items"][0]
            return (f"{tr['artists'][0]['name']} - {tr['name']}",
                    tr["album"]["images"][0]["url"] if tr.get("album", {}).get("images") else "")
    except Exception as e:
        print(f"spotify err: {e}")
    return None, None

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    uid = message.from_user.id
    lang_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="RU Русский", callback_data="lang_ru"),
        InlineKeyboardButton(text="GB English", callback_data="lang_en")]])
    mini_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=get_text(uid, "open_app"), web_app=WebAppInfo(url=WEBAPP_URL))]], resize_keyboard=True)
    await message.answer(get_text(uid, "welcome", name=message.from_user.first_name) + "\n\n" +
                         get_text(uid, "search_prompt") + "\n\n" + get_text(uid, "choose_lang"), reply_markup=lang_kb)
    await message.answer("Открой Mini App для просмотра плейлистов:", reply_markup=mini_kb)

@dp.callback_query(lambda c: c.data.startswith("lang_"))
async def cb_lang(callback: types.CallbackQuery):
    user_languages[str(callback.from_user.id)] = callback.data.split("_")[1]
    await callback.message.edit_text(get_text(callback.from_user.id, "lang_set_ru" if callback.data.endswith("ru") else "lang_set_en"))
    await callback.answer()

@dp.message(F.text & ~F.text.startswith("/"))
async def handle_message(message: types.Message):
    uid = message.from_user.id
    query = message.text
    status_msg = await message.answer(get_text(uid, "searching", query=query))
    spotify_name, spotify_cover = await asyncio.to_thread(search_spotify, query)
    yt_url, yt_thumb = await search_youtube_api(spotify_name or query)
    if not yt_url:
        await status_msg.edit_text(get_text(uid, "not_found")); return
    await status_msg.edit_text(get_text(uid, "downloading"))
    try:
        filename = await download_mp3(yt_url, spotify_name or "")
        last_track[uid] = {"name": spotify_name or query, "cover_url": spotify_cover or yt_thumb or ""}
        if os.path.getsize(filename) > 50 * 1024 * 1024:
            await status_msg.edit_text(get_text(uid, "too_big")); os.remove(filename); return
        pl_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=get_text(uid, "add_to_playlist"), callback_data="pl_menu")]])
        await message.answer_audio(audio=types.FSInputFile(filename, filename=os.path.basename(filename)),
                                   caption=f"🎵 {spotify_name or query}", reply_markup=pl_kb)
        await status_msg.edit_text(get_text(uid, "done"))
        os.remove(filename)
    except Exception as e:
        await status_msg.edit_text(get_text(uid, "error", e=str(e)))

@dp.callback_query(lambda c: c.data == "pl_menu")
async def pl_menu(callback: types.CallbackQuery):
    pls = load_playlists().get(str(callback.from_user.id), {})
    if not pls:
        await callback.answer(get_text(callback.from_user.id, "create_playlist_first"), show_alert=True); return
    rows = [[InlineKeyboardButton(text=f"📁 {n}", callback_data=f"pl_add:{n}")] for n in pls.keys()]
    await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer(get_text(callback.from_user.id, "select_playlist"))

@dp.callback_query(lambda c: c.data.startswith("pl_add:"))
async def pl_add(callback: types.CallbackQuery):
    uid = callback.from_user.id
    name = callback.data.split(":", 1)[1]
    info = last_track.get(uid)
    if not info:
        await callback.answer(get_text(uid, "no_track"), show_alert=True); return
    data = load_playlists()
    udata = data.setdefault(str(uid), {})
    if name not in udata:
        await callback.answer(get_text(uid, "playlist_not_found"), show_alert=True); return
    tname = info.get("name", get_text(uid, "unknown_track"))
    if any(t.get("name") == tname for t in udata[name]):
        await callback.answer(get_text(uid, "already_in_playlist"), show_alert=True); return
    td = {"name": tname}
    if info.get("cover_url"): td["cover_url"] = info["cover_url"]
    udata[name].append(td)
    save_playlists(data)
    await callback.answer(get_text(uid, "added_to_playlist", name=name))

async def start_bot():
    global bot
    bot = Bot(token=TELEGRAM_BOT_TOKEN)
    print("✅ Telegram бот запущен!")
    await dp.start_polling(bot, skip_updates=True)

async def main():
    port = int(os.getenv("PORT", 8000))
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port))
    print(f"🚀 Запуск сервера на порту {port} и бота...")
    await asyncio.gather(server.serve(), start_bot())

if __name__ == "__main__":
    asyncio.run(main())
