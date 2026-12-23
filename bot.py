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

SONG_NAME = "MONTAGEM GUERREIREO (Super Slowed)"

TITLES = [
    "Did you see this sacrifice? #chess #shorts",
    "Can you find the brilliant move? #chess #shorts",
    "This sacrifice breaks the position! #chess #shorts",
    "Would you play this sacrifice? #chess #shorts",
    "Pure brilliance on the chessboard! #chess #shorts",
    "Only 1% spot this sacrifice... #chess #shorts",
    "A genius sacrifice you need to see #chess #shorts",
    "He gave up EVERYTHING for this move #chess #shorts",
    "The boldest sacrifice imaginable #chess #shorts",
    "This chess move is pure art #chess #shorts",
    "Did you catch the tactic? #chess #shorts",
    "When a sacrifice changes everything #chess #shorts",
    "Rate this sacrifice 1-10! #chess #shorts",
    "A textbook brilliant move! #chess #shorts",
    "Wait for the sacrifice... #chess #shorts",
    "No way this move works! #chess #shorts",
    "Insane chess sacrifice! #chess #shorts",
    "Most players miss this sacrifice #chess #shorts",
    "Check out this cold-blooded sacrifice #chess #shorts",
    "Chess tactics at their finest #chess #shorts",
]


def _recapture_swing(board_after_move: chess.Board, sac_square: int) -> int:
    """
    Estimate net material swing from the sacrificer's perspective after recaptures
    on `sac_square` (SEE-style). Negative means a net material loss (sacrifice).
    """
    sac_piece = board_after_move.piece_at(sac_square)
    if not sac_piece:
        return 0

    def see(pos: chess.Board, sq: int) -> int:
        attackers = []
        for m in pos.legal_moves:
            if m.to_square == sq:
                p = pos.piece_at(m.from_square)
                if p:
                    attackers.append((VALUE[p.piece_type], m))
        if not attackers:
            return 0
        attackers.sort(key=lambda x: x[0])
        _, best_cap = attackers[0]
        captured = pos.piece_at(best_cap.to_square)
        gain = VALUE[captured.piece_type] if captured else 0
        nxt = pos.copy(stack=False)
        nxt.push(best_cap)
        return max(0, gain - see(nxt, sq))

    opp_caps = [m for m in board_after_move.legal_moves if m.to_square == sac_square]
    if not opp_caps:
        return 0

    opp_caps.sort(key=lambda m: VALUE[board_after_move.piece_at(m.from_square).piece_type])
    first_cap = opp_caps[0]
    taken_by_opp = VALUE[board_after_move.piece_at(first_cap.from_square).piece_type]

    nxt = board_after_move.copy(stack=False)
    nxt.push(first_cap)
    return see(nxt, sac_square) - taken_by_opp


def classify_reply(board_before_reply: chess.Board) -> str:
    """Return 'forced' if there is only 1 legal reply, otherwise 'not_forced'."""
    return "forced" if sum(1 for _ in board_before_reply.legal_moves) == 1 else "not_forced"


def parse(fen, moves):
    """Find a true sacrifice (negative net exchange after recapture chain) with two lead-in moves.
    Return (start_fen, san_moves, black_is_attacking, reply_status), or None if none found."""
    ucis = moves.split()
    board = chess.Board(fen)
    history = [board.fen()]

    for i, uci in enumerate(ucis[:-1]):
        move = chess.Move.from_uci(uci)
        mover_piece = board.piece_at(move.from_square)
        target_piece = board.piece_at(move.to_square)
        board.push(move)
        history.append(board.fen())

        reply = chess.Move.from_uci(ucis[i + 1])

        if i >= 3 and i % 2 == 1 and mover_piece:
            direct_gain = VALUE[target_piece.piece_type] if target_piece else 0
            opp_can_take = any(m.to_square == move.to_square for m in board.legal_moves)
            puzzle_captures = reply.to_square == move.to_square

            if opp_can_take or puzzle_captures:
                swing = _recapture_swing(board, move.to_square)
                net_material = direct_gain + swing

                if net_material <= -2 and VALUE[mover_piece.piece_type] >= 3:
                    reply_status = classify_reply(board)
                    start_idx = max(0, i - 2)
                    start_board = chess.Board(history[start_idx])
                    start_fen, black = start_board.fen(), start_board.turn == chess.BLACK
                    sans = []
                    for u in ucis[start_idx:i + 1]:
                        m = chess.Move.from_uci(u)
                        sans.append(start_board.san(m))
                        start_board.push(m)
                    return start_fen, sans, black, reply_status

    return None


def make_pool(size=20000):
    """Stream the free Lichess puzzle database and keep the sacrifices."""
    request = urllib.request.Request(DB, headers={"User-Agent": "chess-edit-bot"})
    with urllib.request.urlopen(request) as response, open(POOL, "w", newline="") as out:
        text = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(response), encoding="utf-8")
        writer, count = csv.writer(out), 0
        for row in csv.DictReader(text):
            if "sacrifice" in row["Themes"].split():
                parsed = parse(row["FEN"], row["Moves"])
                if parsed:
                    _, _, _, reply_status = parsed
                    writer.writerow([row["PuzzleId"], row["FEN"], row["Moves"], reply_status])
                    count += 1
                    if count == size:
                        break


def pick(require_forced=False):
    if not os.path.exists(POOL):
        make_pool()
    used = set(open(USED).read().split()) if os.path.exists(USED) else set()
    with open(POOL, newline="") as f:
        rows = [row for row in csv.reader(f) if row[0] not in used]
        candidates = [
            row for row in rows
            if not require_forced or (len(row) > 3 and row[3] == "forced")
        ]
        return random.choice(candidates or rows)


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


def build_description(puzzle_id, sans, reply_status):
    move_line = " -> ".join(sans)
    reply_note = "The opponent's reply was FORCED (only legal move)." if reply_status == "forced" else "The opponent's reply was NOT forced."
    return (
        f"Did you spot this chess sacrifice before the reveal?\n\n"
        f"Moves in this edit:\n"
        f"1. {sans[0]}  |  2. {sans[1]}  |  3. {sans[2]}!!\n"
        f"Sequence: {move_line}\n"
        f"Reply status: {reply_note}\n\n"
        f"Puzzle from Lichess: https://lichess.org/training/{puzzle_id}\n\n"
        f"Song: {SONG_NAME}\n\n"
        f"--- About Chess Terms ---\n"
        f"What is Chess?\n"
        f"Chess is a classic two-player strategy board game played on an 8x8 checkered board. "
        f"Each side commands 16 pieces—pawns, knights, bishops, rooks, a queen, and a king—with "
        f"the goal of checkmating the opponent's king.\n\n"
        f"What is a Brilliant Move (!!)?\n"
        f"A brilliant move is a strong, often surprising move that usually involves a piece "
        f"sacrifice to gain a decisive tactical advantage, launch a winning attack, or force checkmate.\n\n"
        f"What is a Sacrifice?\n"
        f"A sacrifice in chess is intentionally giving up material (like a knight, bishop, rook, "
        f"or queen) in exchange for something more valuable—such as checkmate, a huge attack, "
        f"better piece activity, or winning back even more material later.\n\n"
        f"#chess #chessedits #chessshorts #chesspuzzle #chesstactics #brilliantmove "
        f"#sacrifice #chesssacrifice #lichess #chessedit #shorts #viral #boardgames "
        f"#strategy #checkmate"
    )


def upload(puzzle_id, sans, reply_status):
    credentials = Credentials(
        None, refresh_token=os.environ["YT_REFRESH_TOKEN"], client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"], token_uri="https://oauth2.googleapis.com/token")
    title = random.choice(TITLES)
    description = build_description(puzzle_id, sans, reply_status)
    body = {
        "snippet": {"title": title,
                    "description": description,
                    "categoryId": "20"},
        "status": {"privacyStatus": os.environ.get("PRIVACY", "private"), "selfDeclaredMadeForKids": False},
    }
    result = build("youtube", "v3", credentials=credentials).videos().insert(
        part="snippet,status", body=body, media_body=MediaFileUpload(VIDEO, resumable=True)).execute()
    print("Title:", title)
    print("Uploaded: https://youtube.com/shorts/" + result["id"])


if __name__ == "__main__":
    row = pick(require_forced=False)
    puzzle_id, fen, moves = row[0], row[1], row[2]
    start, sans, black, reply_status = parse(fen, moves)
    print("Puzzle", puzzle_id, sans, f"reply={reply_status}")
    render(start, sans, black)
    upload(puzzle_id, sans, reply_status)
    with open(USED, "a") as f:
        f.write(puzzle_id + "\n")
