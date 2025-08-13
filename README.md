# Python Telegram Parser


This is an automation effort for the photography galleries site I have.

The whole idea is to re-publish photographs to a Telegram group upon them being published on the Web site (done separately with completely different technologies) and backwards: bring photographs published to the Telegram group to the Web site (this is what this script is about).

The whole development is in its experimental phase, so this Python script is operating separately on its own. Plus, it has its own file storage, Web interface, database and logging.

It might be called from outside via cron when implemented, or the whole Web site rebuilt with Python as an alternative, and this script becoming part of the new site.

The future will tell.

## Setup Instructions:

### Install additional requirements:

pip install fastapi uvicorn pillow imagehash opencv-python python-multipart pydantic
Download YOLOv3 files:

wget https://raw.githubusercontent.com/pjreddie/darknet/master/data/coco.names  
wget https://pjreddie.com/media/files/yolov3.weights  
wget https://raw.githubusercontent.com/pjreddie/darknet/master/cfg/yolov3.cfg

## The system will:

* Monitor yTelegram channel for new media
* Analyze and tag images automatically
* Provide a web interface at [http://localhost:8000](http://localhost:8000/)
* Respond to Telegram bot commands if configured

## Key Features

### 1. Web Interface

* FastAPI Backend: Provides a RESTful API for the frontend
* Jinja2 Templates: For rendering the browser interface
* Media Browser: Shows all collected media with metadata and tags
* Search Functionality: Filter by date, user, or tags
* Browser template features filter UI
* Similar images display
* Category badges
* Responsive design (needs CSS implementation)

### 2. User Authentication for Web Interface

* HTTP Basic Authentication with configurable credentials
* Protected routes using FastAPI dependencies
* User management in SQLite database
* Session security with proper password handling

### 3. Advanced Search Filters

* Multi-parameter search (text, username, tags, dates, category)
* NSFW filtering options
* Similarity search to find visually similar images
* Combined filters with AND logic

### 4. Image Analysis & Tagging

* Perceptual Hashing: Uses imagehash to generate phash fingerprints for duplicate detection
* Object Detection: Uses OpenCV with YOLOv3 to detect objects in images (requires yolov3.weights and yolov3.cfg)
* Tag Storage: Stores detected tags in the database for searchability

### 5. Image Similarity Search

* Perceptual hashing (phash) for each image
* Similarity threshold configuration
* Database storage of similar image pairs
* API endpoint to find similar images
* Bot command (/similar_[id]) to find matches

### 6. Automatic Categorization

* Rule-based categorization using tags and captions
* Common categories (nature, people, food, animals, vehicles)
* NSFW detection with keyword matching
* Category-based filtering in search

### 7. Telegram Bot Commands

* /start: Shows help message
* /search [query]: Searches media by tags or caption
* Similar image search (/similar_[id])
* /recent [N]: Shows recent N media items
* /stats: Shows statistics about collected media
* /tags: Tag listing

* Category information in results
* Improved formatting of responses
