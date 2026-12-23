"""Pick a sacrifice puzzle, render the edit with chess-edit-creator.html, upload it to YouTube."""
import base64, csv, functools, io, os, random, subprocess, threading, urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import chess, zstandard
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from playwright.sync_api import sync_playwright

DB = "https://database.lichess.org/lichess_db_puzzle.csv.zst"
POOL, USED, VIDEO = "puzzles.csv", "used.txt", "edit.mp4"
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}
ICONS = ("great", "best", "brilliant")   # 1. move, reply, 2. the sacrifice


def parse(fen, moves):
    """Find a sacrifice with two moves leading into it.
    Return (fen, san_moves, black_is_attacking), or None if the puzzle has none."""
    ucis = moves.split()
    board = chess.Board(fen)
    # ucis[0] is the setup move, odd numbers are the attacker's. The sacrifice must be the 3rd or later.
    for i, uci in enumerate(ucis[:-1]):
        move = chess.Move.from_uci(uci)
        if i >= 3 and i % 2 == 1:
            mover, taken = board.piece_at(move.from_square), board.piece_at(move.to_square)
            gained = VALUE[taken.piece_type] if taken else 0
            captured_next = chess.Move.from_uci(ucis[i + 1]).to_square == move.to_square
            if captured_next and VALUE[mover.piece_type] - gained >= 2:
                board.pop()
                board.pop()                      # go back to before the two lead-in moves
                start, black = board.fen(), board.turn == chess.BLACK
                sans = []
                for u in ucis[i - 2:i + 1]:
                    m = chess.Move.from_uci(u)
                    sans.append(board.san(m))
                    board.push(m)
                return start, sans, black
        board.push(move)
    return None


def make_pool(size=20000):
    """Stream the free Lichess puzzle database and keep the sacrifices."""
    request = urllib.request.Request(DB, headers={"User-Agent": "chess-edit-bot"})
    with urllib.request.urlopen(request) as response, open(POOL, "w", newline="") as out:
        text = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(response), encoding="utf-8")
        writer, count = csv.writer(out), 0
        for row in csv.DictReader(text):
            if "sacrifice" in row["Themes"].split() and parse(row["FEN"], row["Moves"]):
                writer.writerow([row["PuzzleId"], row["FEN"], row["Moves"]])
                count += 1
                if count == size:
                    break


def pick():
    if not os.path.exists(POOL):
        make_pool()
    used = set(open(USED).read().split()) if os.path.exists(USED) else set()
    with open(POOL, newline="") as f:
        return random.choice([row for row in csv.reader(f) if row[0] not in used])


def render(fen, sans, black):
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory="."))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/chess-edit-creator.html")
        page.wait_for_function("audio !== undefined && icons.length > 0")
        page.fill("#fen", fen)
        page.fill("#pgn", " ".join(sans))
        for i, name in enumerate(ICONS):
            label = page.eval_on_selector(
                f"#i{i}", "(s, n) => [...s.options].find(o => o.text.includes(n)).text", name)
            page.select_option(f"#i{i}", label=label)
        page.set_checked("#flip", black)
        if not page.is_enabled("#record"):
            raise RuntimeError(page.inner_text("#msg"))
        frames = page.evaluate("totalFrames()")
        ffmpeg = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", "30", "-i", "-",
             "-i", "audio1.mp3", "-af", "apad", "-t", str(frames / 30),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", VIDEO],
            stdin=subprocess.PIPE)
        for n in range(frames):
            data = page.evaluate(
                "n => { draw(n); return document.getElementById('c').toDataURL('image/jpeg', 0.95); }", n)
            ffmpeg.stdin.write(base64.b64decode(data.split(",")[1]))
        ffmpeg.stdin.close()
        if ffmpeg.wait():
            raise RuntimeError("ffmpeg failed")
        browser.close()
    server.shutdown()


def upload(puzzle_id):
    credentials = Credentials(
        None, refresh_token=os.environ["YT_REFRESH_TOKEN"], client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"], token_uri="https://oauth2.googleapis.com/token")
    body = {
        "snippet": {"title": "Did you see this sacrifice? #chess #shorts",
                    "description": f"Puzzle from Lichess: https://lichess.org/training/{puzzle_id}",
                    "categoryId": "20"},
        "status": {"privacyStatus": os.environ.get("PRIVACY", "private"), "selfDeclaredMadeForKids": False},
    }
    result = build("youtube", "v3", credentials=credentials).videos().insert(
        part="snippet,status", body=body, media_body=MediaFileUpload(VIDEO, resumable=True)).execute()
    print("Uploaded: https://youtube.com/shorts/" + result["id"])


if __name__ == "__main__":
    puzzle_id, fen, moves = pick()
    start, sans, black = parse(fen, moves)
    print("Puzzle", puzzle_id, sans)
    render(start, sans, black)
    upload(puzzle_id)
    with open(USED, "a") as f:
        f.write(puzzle_id + "\n")

