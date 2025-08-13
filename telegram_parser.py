import os
import asyncio
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, Request, Depends, HTTPException, status, Form
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
from PIL import Image
import imagehash
import cv2
import numpy as np
from telethon import TelegramClient, events, Button
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument, PeerUser
from typing import List, Optional
from pydantic import BaseModel
import secrets

# Configuration
api_id = 'YOUR_API_ID'
api_hash = 'YOUR_API_HASH'
channel_username = 'YOUR_CHANNEL_USERNAME'
download_path = 'downloaded_media'
database_file = 'telegram_parser.db'
metadata_file = 'metadata.csv'
bot_token = 'YOUR_BOT_TOKEN'
web_username = 'admin'  # Web interface credentials
web_password = 'securepassword'
similarity_threshold = 5  # PHash difference threshold for similarity

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('telegram_parser.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Create directories
Path(download_path).mkdir(parents=True, exist_ok=True)

# Database setup with new schema
def init_db():
    conn = sqlite3.connect(database_file)
    cursor = conn.cursor()

    # Main media table
    cursor.execute('''
                   CREATE TABLE IF NOT EXISTS media (
                                                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                                                        message_id INTEGER UNIQUE,
                                                        file_path TEXT UNIQUE,
                                                        file_type TEXT,
                                                        username TEXT,
                                                        user_id INTEGER,
                                                        caption TEXT,
                                                        post_date TEXT,
                                                        download_date TEXT,
                                                        phash TEXT,
                                                        width INTEGER,
                                                        height INTEGER,
                                                        category TEXT,
                                                        is_nsfw BOOLEAN DEFAULT 0
                   )
                   ''')

    # Tags table
    cursor.execute('''
                   CREATE TABLE IF NOT EXISTS tags (
                                                       id INTEGER PRIMARY KEY AUTOINCREMENT,
                                                       media_id INTEGER,
                                                       tag TEXT,
                                                       confidence REAL,
                                                       FOREIGN KEY(media_id) REFERENCES media(id)
                       )
                   ''')

    # Similar images table
    cursor.execute('''
                   CREATE TABLE IF NOT EXISTS similar_images (
                                                                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                                                                 media_id1 INTEGER,
                                                                 media_id2 INTEGER,
                                                                 similarity_score INTEGER,
                                                                 FOREIGN KEY(media_id1) REFERENCES media(id),
                       FOREIGN KEY(media_id2) REFERENCES media(id)
                       )
                   ''')

    # Users table for web auth
    cursor.execute('''
                   CREATE TABLE IF NOT EXISTS users (
                                                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                                                        username TEXT UNIQUE,
                                                        password_hash TEXT
                   )
                   ''')

    # Add default user if not exists
    cursor.execute('SELECT 1 FROM users WHERE username = ?', (web_username,))
    if not cursor.fetchone():
        cursor.execute(
            'INSERT INTO users (username, password_hash) VALUES (?, ?)',
            (web_username, secrets.token_hex(16))  # In production, use proper hashing
        )

    conn.commit()
    conn.close()

# Security setup
security = HTTPBasic()

def verify_credentials(credentials: HTTPBasicCredentials = Depends(security)):
    conn = sqlite3.connect(database_file)
    cursor = conn.cursor()
    cursor.execute(
        'SELECT password_hash FROM users WHERE username = ?',
        (credentials.username,)
    )
    result = cursor.fetchone()
    conn.close()

    if not result or not secrets.compare_digest(
            credentials.password.encode('utf-8'),
            web_password.encode('utf-8')  # In production, compare hashes
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username

# Web Interface Setup with Auth
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

class SearchFilters(BaseModel):
    query: Optional[str] = None
    username: Optional[str] = None
    tags: Optional[List[str]] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    category: Optional[str] = None
    similar_to: Optional[int] = None
    nsfw_only: Optional[bool] = None
    safe_only: Optional[bool] = None

# Image Analysis Enhancements
def calculate_phash(image_path):
    try:
        with Image.open(image_path) as img:
            return str(imagehash.phash(img))
    except Exception as e:
        logger.error(f"Could not calculate phash for {image_path}: {e}")
        return None

def detect_objects(image_path):
    try:
        # Load YOLO model
        net = cv2.dnn.readNet('yolov3.weights', 'yolov3.cfg')
        classes = open('coco.names').read().strip().split('\n')

        image = cv2.imread(image_path)
        blob = cv2.dnn.blobFromImage(image, 1/255, (416, 416), swapRB=True, crop=False)
        net.setInput(blob)
        outs = net.forward(net.getUnconnectedOutLayersNames())

        class_ids = []
        confidences = []
        for out in outs:
            for detection in out:
                scores = detection[5:]
                class_id = np.argmax(scores)
                confidence = scores[class_id]
                if confidence > 0.5:
                    class_ids.append(class_id)
                    confidences.append(float(confidence))

        return list(set([classes[class_id] for class_id in class_ids]))
    except Exception as e:
        logger.error(f"Object detection failed for {image_path}: {e}")
        return []

def categorize_media(tags, caption):
    """Automatic categorization based on tags and caption"""
    category_rules = {
        'nature': ['tree', 'plant', 'flower', 'mountain', 'sky'],
        'people': ['person', 'man', 'woman', 'child', 'face'],
        'food': ['food', 'fruit', 'vegetable', 'pizza', 'banana'],
        'animals': ['dog', 'cat', 'bird', 'horse', 'elephant'],
        'vehicles': ['car', 'truck', 'bus', 'motorcycle', 'bicycle']
    }

    text = caption.lower() + ' ' + ' '.join(tags)
    for category, keywords in category_rules.items():
        if any(keyword in text for keyword in keywords):
            return category
    return 'other'

def is_nsfw(tags, caption):
    nsfw_keywords = ['nude', 'sexy', 'underwear', 'bikini', 'lingerie']
    text = caption.lower() + ' ' + ' '.join(tags)
    return any(keyword in text for keyword in nsfw_keywords)

def find_similar_images(phash, media_id):
    """Find visually similar images using phash"""
    if not phash:
        return []

    conn = sqlite3.connect(database_file)
    cursor = conn.cursor()
    cursor.execute('SELECT id, phash FROM media WHERE phash IS NOT NULL AND id != ?', (media_id,))
    all_images = cursor.fetchall()

    similar = []
    target_hash = imagehash.hex_to_hash(phash)

    for img_id, img_phash in all_images:
        if img_phash:
            diff = target_hash - imagehash.hex_to_hash(img_phash)
            if diff <= similarity_threshold:
                similar.append((img_id, diff))

    # Save similar images to database
    for img_id, diff in similar:
        cursor.execute('''
                       INSERT OR IGNORE INTO similar_images 
            (media_id1, media_id2, similarity_score)
            VALUES (?, ?, ?)
                       ''', (media_id, img_id, diff))

    conn.commit()
    conn.close()
    return similar

# Web Routes with Authentication
@app.get("/")
async def browse_media(
        request: Request,
        username: str = Depends(verify_credentials),
        q: Optional[str] = None,
        username_filter: Optional[str] = None,
        tag: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        category: Optional[str] = None
):
    conn = sqlite3.connect(database_file)
    cursor = conn.cursor()

    query = '''
            SELECT m.*, GROUP_CONCAT(t.tag, ', ') as tags
            FROM media m
                     LEFT JOIN tags t ON m.id = t.media_id
            WHERE 1=1 \
            '''
    params = []

    if q:
        query += ' AND (m.caption LIKE ? OR m.username LIKE ?)'
        params.extend([f'%{q}%', f'%{q}%'])

    if username_filter:
        query += ' AND m.username = ?'
        params.append(username_filter)

    if tag:
        query += ' AND t.tag = ?'
        params.append(tag)

    if date_from:
        query += ' AND m.post_date >= ?'
        params.append(date_from)

    if date_to:
        query += ' AND m.post_date <= ?'
        params.append(date_to)

    if category:
        query += ' AND m.category = ?'
        params.append(category)

    query += ' GROUP BY m.id ORDER BY m.post_date DESC'

    cursor.execute(query, params)
    media_items = cursor.fetchall()
    conn.close()

    return templates.TemplateResponse("browser.html", {
        "request": request,
        "media_items": media_items,
        "username": username
    })

@app.post("/search")
async def advanced_search(
        request: Request,
        filters: SearchFilters,
        username: str = Depends(verify_credentials)
):
    conn = sqlite3.connect(database_file)
    cursor = conn.cursor()

    base_query = '''
                 SELECT m.*, GROUP_CONCAT(t.tag, ', ') as tags
                 FROM media m
                          LEFT JOIN tags t ON m.id = t.media_id
                 WHERE 1=1 \
                 '''
    params = []

    if filters.query:
        base_query += ' AND (m.caption LIKE ? OR m.username LIKE ?)'
        params.extend([f'%{filters.query}%', f'%{filters.query}%'])

    if filters.username:
        base_query += ' AND m.username = ?'
        params.append(filters.username)

    if filters.tags:
        for tag in filters.tags:
            base_query += ' AND m.id IN (SELECT media_id FROM tags WHERE tag = ?)'
            params.append(tag)

    if filters.date_from:
        base_query += ' AND m.post_date >= ?'
        params.append(filters.date_from)

    if filters.date_to:
        base_query += ' AND m.post_date <= ?'
        params.append(filters.date_to)

    if filters.category:
        base_query += ' AND m.category = ?'
        params.append(filters.category)

    if filters.similar_to:
        base_query += '''
            AND m.id IN (
                SELECT media_id2 FROM similar_images 
                WHERE media_id1 = ?
                UNION
                SELECT media_id1 FROM similar_images 
                WHERE media_id2 = ?
            )
        '''
        params.extend([filters.similar_to, filters.similar_to])

    if filters.nsfw_only:
        base_query += ' AND m.is_nsfw = 1'

    if filters.safe_only:
        base_query += ' AND m.is_nsfw = 0'

    base_query += ' GROUP BY m.id ORDER BY m.post_date DESC'

    cursor.execute(base_query, params)
    results = cursor.fetchall()
    conn.close()

    return {"results": results}

@app.get("/similar/{media_id}")
async def find_similar(
        media_id: int,
        username: str = Depends(verify_credentials)
):
    conn = sqlite3.connect(database_file)
    cursor = conn.cursor()

    cursor.execute('''
                   SELECT m.*, GROUP_CONCAT(t.tag, ', ') as tags
                   FROM media m
                            LEFT JOIN tags t ON m.id = t.media_id
                   WHERE m.id IN (
                       SELECT media_id2 FROM similar_images WHERE media_id1 = ?
                       UNION
                       SELECT media_id1 FROM similar_images WHERE media_id2 = ?
                   )
                   GROUP BY m.id
                   ORDER BY (
                                SELECT MIN(similarity_score)
                                FROM similar_images
                                WHERE (media_id1 = ? AND media_id2 = m.id)
                                   OR (media_id1 = m.id AND media_id2 = ?)
                            )
                   ''', (media_id, media_id, media_id, media_id))

    similar_items = cursor.fetchall()
    conn.close()

    return {"similar_items": similar_items}

# Telegram Bot Commands with Similarity Search
async def setup_bot_commands(bot):
    @bot.on(events.NewMessage(pattern='/start'))
    async def start(event):
        await event.respond("""
        📸 Media Parser Bot
        Available commands:
        /search [query] - Search media by tags or caption
        /similar [id] - Find visually similar images
        /recent [N] - Show recent N media items (default 5)
        /tags - List all available tags
        /stats - Show statistics
        """)

    @bot.on(events.NewMessage(pattern='/search'))
    async def search(event):
        query = event.raw_text[8:].strip()
        conn = sqlite3.connect(database_file)
        cursor = conn.cursor()

        cursor.execute('''
                       SELECT m.*, GROUP_CONCAT(t.tag, ', ') as tags
                       FROM media m
                                LEFT JOIN tags t ON m.id = t.media_id
                       WHERE m.caption LIKE ? OR m.username LIKE ? OR t.tag LIKE ?
                       GROUP BY m.id
                       ORDER BY m.post_date DESC
                           LIMIT 10
                       ''', (f'%{query}%', f'%{query}%', f'%{query}%'))

        results = cursor.fetchall()
        conn.close()

        if not results:
            await event.respond("🔍 No results found")
            return

        response = "🔍 Search Results:\n\n"
        for item in results:
            response += (
                f"🆔 {item[1]}\n"
                f"👤 {item[4]}\n"
                f"📅 {item[7]}\n"
                f"🏷️ {item[12]}\n"
                f"📝 {item[6][:50]}...\n"
                f"🔗 /show_{item[1]}\n"
                f"👀 /similar_{item[0]}\n\n"
            )

        await event.respond(response)

    @bot.on(events.NewMessage(pattern='/similar_(\d+)'))
    async def similar_images(event):
        media_id = int(event.pattern_match.group(1))
        conn = sqlite3.connect(database_file)
        cursor = conn.cursor()

        cursor.execute('''
                       SELECT m.*, GROUP_CONCAT(t.tag, ', ') as tags
                       FROM media m
                                LEFT JOIN tags t ON m.id = t.media_id
                       WHERE m.id IN (
                           SELECT media_id2 FROM similar_images WHERE media_id1 = ?
                           UNION
                           SELECT media_id1 FROM similar_images WHERE media_id2 = ?
                       )
                       GROUP BY m.id
                       ORDER BY (
                                    SELECT MIN(similarity_score)
                                    FROM similar_images
                                    WHERE (media_id1 = ? AND media_id2 = m.id)
                                       OR (media_id1 = m.id AND media_id2 = ?)
                                )
                           LIMIT 5
                       ''', (media_id, media_id, media_id, media_id))

        similar = cursor.fetchall()
        conn.close()

        if not similar:
            await event.respond("No similar images found")
            return

        response = f"🖼️ Images similar to {media_id}:\n\n"
        for item in similar:
            response += (
                f"🆔 {item[1]}\n"
                f"👤 {item[4]}\n"
                f"📅 {item[7]}\n"
                f"🏷️ {item[12]}\n"
                f"📝 {item[6][:50]}...\n"
                f"🔗 /show_{item[1]}\n\n"
            )

        await event.respond(response)

# Main Media Processing
async def process_media(client, event):
    try:
        message = event.message
        message_id = message.id

        if is_downloaded(message_id):
            logger.info(f"Message {message_id} already processed, skipping")
            return

        # Get user info
        user_info = await get_user_info(client, message.from_id.user_id if message.from_id else None)
        username = user_info.get('username') or f"{user_info.get('first_name', '')} {user_info.get('last_name', '')}".strip()

        # Get caption and date
        caption = message.text or message.caption or ""
        post_date = message.date

        # Process media
        media = message.media
        if isinstance(media, MessageMediaPhoto):
            media_type = 'photo'
            ext = '.jpg'
        elif isinstance(media, MessageMediaDocument):
            media_type = 'document'
            ext = os.path.splitext(media.document.attributes[0].file_name)[1] if hasattr(media.document, 'attributes') else '.bin'
        else:
            return

        # Create filename and download
        timestamp = post_date.strftime('%Y-%m-%d_%H-%M-%S')
        safe_username = "".join(c for c in str(username) if c.isalnum() or c in (' ', '_')).strip().replace(' ', '_')
        safe_caption = "".join(c for c in caption[:50] if c.isalnum() or c in (' ', '_')).strip().replace(' ', '_')

        media_folder = os.path.join(download_path, media_type)
        os.makedirs(media_folder, exist_ok=True)

        file_name = f"{timestamp}_{safe_username or 'unknown'}_{message_id}_{safe_caption or 'no_caption'}{ext}"
        file_path = os.path.join(media_folder, file_name)

        await event.download_media(file=file_path)

        # Analyze media
        width, height = 0, 0
        phash = None
        tags = []
        category = None
        is_nsfw_flag = False

        if media_type == 'photo':
            try:
                with Image.open(file_path) as img:
                    width, height = img.size
                    phash = str(imagehash.phash(img))

                tags = detect_objects(file_path)
                category = categorize_media(tags, caption)
                is_nsfw_flag = is_nsfw(tags, caption)
            except Exception as e:
                logger.error(f"Image analysis failed: {e}")

        # Save to database
        conn = sqlite3.connect(database_file)
        cursor = conn.cursor()

        cursor.execute('''
                       INSERT INTO media (
                           message_id, file_path, file_type, username, user_id,
                           caption, post_date, download_date, phash, width, height,
                           category, is_nsfw
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ''', (
                           message_id, file_path, media_type, username,
                           message.from_id.user_id if message.from_id else None,
                           caption, post_date.isoformat(), datetime.now().isoformat(),
                           phash, width, height, category, is_nsfw_flag
                       ))

        media_id = cursor.lastrowid

        # Save tags
        for tag in tags:
            cursor.execute('''
                           INSERT INTO tags (media_id, tag)
                           VALUES (?, ?)
                           ''', (media_id, tag))

        conn.commit()
        conn.close()

        # Find similar images if it's a photo
        if phash:
            find_similar_images(phash, media_id)

        logger.info(f"Processed media {message_id} with category '{category}' and tags: {tags}")

    except Exception as e:
        logger.error(f"Error processing message {message_id}: {e}", exc_info=True)

async def main():
    init_db()

    # Start web interface
    web_interface = asyncio.create_task(asyncio.to_thread(run_web_interface))

    # Start Telegram client
    client = TelegramClient('session_name', api_id, api_hash)
    await client.start()

    # Start bot if token is provided
    if bot_token:
        bot = TelegramClient('bot_session', api_id, api_hash).start(bot_token=bot_token)
        await setup_bot_commands(bot)
        asyncio.create_task(bot.run_until_disconnected())

    # Set up channel monitor
    @client.on(events.NewMessage(chats=channel_username))
    async def handler(event):
        if event.message.media:
            await process_media(client, event)

    logger.info("All systems running! Web interface at http://localhost:8000")
    await client.run_until_disconnected()

def run_web_interface():
    uvicorn.run(app, host="0.0.0.0", port=8000)

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Script stopped by user")
    except Exception as e:
        logger.critical(f"Unexpected error: {e}", exc_info=True)
