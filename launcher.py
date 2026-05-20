import os
import sys
import threading
import webbrowser
import time
import subprocess
from app import app, db

def start_flask():
    # Make sure DB exists in EXE mode
    with app.app_context():
        db.create_all()
        # Ensure new columns exist
        try:
            db.session.execute(db.text('ALTER TABLE configuracion_tienda ADD COLUMN printer_name VARCHAR(200) DEFAULT ""'))
            db.session.execute(db.text('ALTER TABLE configuracion_tienda ADD COLUMN auto_print BOOLEAN DEFAULT 1'))
            db.session.execute(db.text('ALTER TABLE configuracion_tienda ADD COLUMN auto_drawer BOOLEAN DEFAULT 1'))
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            
    # Run server without debug, specify port based on env or default to 5000
    port = int(os.environ.get('PORT', 5000))
    # Waitress is a production-grade WSGI server for Windows
    from waitress import serve
    serve(app, host='127.0.0.1', port=port, threads=8, channel_timeout=120)

def get_browser_path():
    paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    ]
    for p in paths:
        if os.path.exists(p):
            return p
    return None

def open_browser():
    time.sleep(1.5)  # Wait for Flask to start
    port = os.environ.get('PORT', 5000)
    url = f'http://127.0.0.1:{port}/'
    
    browser_path = get_browser_path()
    if browser_path:
        # Launch as a native app window (no URL bar, no tabs)
        subprocess.Popen([browser_path, f'--app={url}'])
    else:
        # Fallback to default browser
        webbrowser.open(url)

if __name__ == '__main__':
    # Start Flask in a background thread
    threading.Thread(target=start_flask, daemon=True).start()
    
    # Open the user's default browser as a native window
    open_browser()
    
    # Keep the main process alive
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        sys.exit(0)
