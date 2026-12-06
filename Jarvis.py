import ctypes
import datetime
import math
import queue
import random
import re
import sys
import threading
import tkinter as tk
from urllib.parse import quote_plus
import webbrowser

import psutil
import pyttsx3
import speech_recognition as sr

try:
    import pywhatkit
except ImportError:
    pywhatkit = None


# === State ===
wave_active = {"user": False, "ai": False}
wave_after_ids = {"user": None, "ai": None}
listening = False
voice_in_progress = False
shutting_down = False
favorite_song = None

messages = []  # List of (text, speaker) tuples
chat_scroll_offset = 0  # Pixels scrolled up from the bottom
max_chat_scroll = 0
last_hud_size = (0, 0)

stars = [
    {
        "x": random.randint(0, 1920),
        "y": random.randint(0, 1080),
        "size": random.randint(1, 3),
        "speed": random.uniform(0.3, 1.5),
    }
    for _ in range(100)
]

tts_queue = queue.Queue()


# === Root Setup ===
root = tk.Tk()
root.title("JARVIS Interface")
root.geometry("1280x720")
root.attributes("-fullscreen", True)
root.configure(bg="black")


def toggle_fullscreen(_event=None):
    is_fs = bool(root.attributes("-fullscreen"))
    root.attributes("-fullscreen", not is_fs)


root.bind("<Escape>", toggle_fullscreen)


# === Unified HUD Canvas ===
hud_canvas = tk.Canvas(root, bg="black", highlightthickness=0)
hud_canvas.pack(fill=tk.BOTH, expand=True)


def schedule_ui(func, *args, **kwargs):
    """Safely schedule a UI update onto the Tkinter main thread."""
    if shutting_down:
        return
    try:
        root.after(0, lambda: func(*args, **kwargs) if not shutting_down else None)
    except tk.TclError:
        pass


# === TTS Worker ===
def tts_worker():
    """Dedicated worker thread for pyttsx3 so speech never blocks or conflicts across threads."""
    com_initialized = False
    if sys.platform == "win32":
        try:
            ctypes.windll.ole32.CoInitialize(None)
            com_initialized = True
        except Exception:
            pass

    engine = None
    try:
        engine = pyttsx3.init()
        engine.setProperty("rate", 160)
    except Exception as exc:
        print(f"TTS initialization failed: {exc}")

    try:
        while True:
            item = tts_queue.get()
            if item is None:
                tts_queue.task_done()
                break

            text, on_done = item
            try:
                if not shutting_down:
                    schedule_ui(start_wave, "ai", "#ffaa00")
                    if engine is not None:
                        engine.say(text)
                        engine.runAndWait()
            except Exception as exc:
                print(f"TTS playback error: {exc}")
            finally:
                if not shutting_down:
                    schedule_ui(stop_wave, "ai")
                    if on_done is not None:
                        try:
                            root.after(0, on_done)
                        except tk.TclError:
                            pass
                tts_queue.task_done()
    finally:
        if com_initialized:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


threading.Thread(target=tts_worker, daemon=True).start()


def speak(text, on_done=None):
    """Display an AI chat bubble and speak the message asynchronously."""
    if shutting_down:
        return
    schedule_ui(add_bubble, text, "ai")
    tts_queue.put((text, on_done))


# === Chat Bubbles (Drawn on HUD Canvas so Starfield & Radar Stay Visible) ===
def render_chat():
    global chat_scroll_offset, max_chat_scroll
    hud_canvas.delete("chat")
    w = hud_canvas.winfo_width()
    h = hud_canvas.winfo_height()
    if w <= 1 or h <= 1:
        return

    col_left = w // 3 + 20
    col_right = (2 * w) // 3 - 20
    col_width = col_right - col_left
    if col_width < 120:
        return

    top_bound = 20
    bottom_bound = int(h * 0.80)
    max_text_width = max(120, int(col_width * 0.72))
    pad_x = 12
    pad_y = 7
    gap = 10

    # First pass: measure bubble dimensions to compute total height and clamp scroll offset
    measured = []
    total_height = 0
    for text, speaker in reversed(messages):
        color = "#00ffee" if speaker == "user" else "#ffaa00"
        text_id = hud_canvas.create_text(
            0,
            0,
            text=text,
            fill=color,
            font=("Consolas", 10, "bold"),
            width=max_text_width,
            anchor="nw",
            tags="chat",
        )
        bbox = hud_canvas.bbox(text_id)
        if not bbox:
            hud_canvas.delete(text_id)
            continue

        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        box_w = tw + pad_x * 2
        box_h = th + pad_y * 2
        measured.append((text_id, speaker, box_w, box_h))
        total_height += box_h + gap

    viewport_height = max(0, bottom_bound - top_bound)
    max_chat_scroll = max(0, total_height - gap - viewport_height)
    chat_scroll_offset = min(chat_scroll_offset, max_chat_scroll)

    # Second pass: position bubbles within viewport bounds
    y_cursor = bottom_bound + chat_scroll_offset
    for text_id, speaker, box_w, box_h in measured:
        bg = "#082932" if speaker == "user" else "#331100"
        border = "#0e4d5e" if speaker == "user" else "#662800"

        box_bottom = y_cursor
        box_top = box_bottom - box_h
        y_cursor = box_top - gap

        if box_top < top_bound or box_bottom > bottom_bound:
            hud_canvas.delete(text_id)
            continue

        if speaker == "user":
            box_left = col_left
            box_right = col_left + box_w
        else:
            box_right = col_right
            box_left = col_right - box_w

        hud_canvas.coords(text_id, box_left + pad_x, box_top + pad_y)
        rect_id = hud_canvas.create_rectangle(
            box_left,
            box_top,
            box_right,
            box_bottom,
            fill=bg,
            outline=border,
            width=1,
            tags="chat",
        )
        hud_canvas.tag_lower(rect_id, text_id)

    hud_canvas.tag_raise("chat")


def add_bubble(text, speaker="user"):
    global chat_scroll_offset
    messages.append((text, speaker))
    chat_scroll_offset = 0
    render_chat()


def on_mousewheel(event):
    global chat_scroll_offset
    if not messages:
        return
    delta = -1 if event.delta < 0 else 1
    chat_scroll_offset = max(0, min(max_chat_scroll, chat_scroll_offset + delta * 30))
    render_chat()


hud_canvas.bind("<MouseWheel>", on_mousewheel)


# === Waveform Animation ===
def get_wave_center(who):
    w = hud_canvas.winfo_width()
    h = hud_canvas.winfo_height()
    cx = w // 6 if who == "user" else (5 * w) // 6
    cy = h // 2
    return w, h, cx, cy


def idle_wave(who, color):
    tag = f"idle_{who}"

    def draw_idle(frame=0):
        if shutting_down:
            return
        hud_canvas.delete(tag)
        w, h, cx, cy = get_wave_center(who)
        if w > 1 and h > 1:
            for angle in range(0, 360, 45):
                rad = math.radians(angle + frame)
                x = cx + 40 * math.cos(rad)
                y = cy + 40 * math.sin(rad)
                hud_canvas.create_oval(
                    x - 2, y - 2, x + 2, y + 2, fill=color, outline=color, tags=tag
                )
        hud_canvas.after(100, draw_idle, frame + 5)

    hud_canvas.after(100, draw_idle)


def start_wave(who, color):
    tag = f"wave_{who}"
    if wave_after_ids[who] is not None:
        try:
            hud_canvas.after_cancel(wave_after_ids[who])
        except tk.TclError:
            pass
        wave_after_ids[who] = None

    wave_active[who] = True

    def draw_wave(frame=0):
        if shutting_down or not wave_active[who]:
            hud_canvas.delete(tag)
            wave_after_ids[who] = None
            return
        hud_canvas.delete(tag)
        w, h, cx, cy = get_wave_center(who)
        if w > 1 and h > 1:
            for i in range(3):
                r = 30 + i * 20 + 5 * math.sin(math.radians(frame * 3))
                hud_canvas.create_oval(
                    cx - r,
                    cy - r,
                    cx + r,
                    cy + r,
                    outline=color,
                    width=2,
                    tags=tag,
                )
        wave_after_ids[who] = hud_canvas.after(50, draw_wave, frame + 1)

    wave_after_ids[who] = hud_canvas.after(50, draw_wave)


def stop_wave(who):
    wave_active[who] = False
    if wave_after_ids[who] is not None:
        try:
            hud_canvas.after_cancel(wave_after_ids[who])
        except tk.TclError:
            pass
        wave_after_ids[who] = None
    hud_canvas.delete(f"wave_{who}")


# === YouTube Playback ===
def _launch_youtube(song):
    try:
        if pywhatkit is not None:
            pywhatkit.playonyt(song)
        else:
            webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(song)}")
    except Exception:
        webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(song)}")


def play_song_on_youtube(song, spoken_prefix="Playing"):
    speak(f"{spoken_prefix} {song} on YouTube.")
    schedule_ui(now_playing_var.set, f"🎶 Now Playing: {song}")
    threading.Thread(target=_launch_youtube, args=(song,), daemon=True).start()


# === Voice Input ===
def take_command():
    r = sr.Recognizer()
    try:
        with sr.Microphone() as source:
            schedule_ui(start_wave, "user", "#00ffee")
            r.adjust_for_ambient_noise(source, duration=0.4)
            audio = r.listen(source, timeout=5, phrase_time_limit=10)
    except sr.WaitTimeoutError:
        if listening and not shutting_down:
            speak("Listening timed out. Please try again.")
        return ""
    except (OSError, AttributeError) as exc:
        if listening and not shutting_down:
            speak(f"Microphone unavailable: {exc}")
        return ""
    except Exception:
        if listening and not shutting_down:
            speak("Could not capture audio from the microphone.")
        return ""
    finally:
        schedule_ui(stop_wave, "user")

    if not listening or shutting_down:
        return ""

    try:
        query = r.recognize_google(audio)
        schedule_ui(add_bubble, query, "user")
        return query.lower()
    except sr.UnknownValueError:
        if listening and not shutting_down:
            speak("Sorry, I didn't catch that.")
        return ""
    except sr.RequestError:
        if listening and not shutting_down:
            speak("Speech recognition service is unavailable.")
        return ""


# === Command Logic ===
def respond(query):
    global favorite_song
    if "time" in query:
        speak(datetime.datetime.now().strftime("The time is %I:%M %p"))
    elif "joke" in query:
        speak(
            random.choice(
                [
                    "Why don't scientists trust atoms? Because they make up everything.",
                    "Why did the developer go broke? Because he used up all his cache.",
                    "Why do Java developers wear glasses? Because they don't C sharp.",
                ]
            )
        )
    elif "my favorite song is" in query:
        song = query.split("my favorite song is", 1)[-1].strip()
        if song:
            favorite_song = song
            speak(f"I'll remember your favorite song is {favorite_song}.")
        else:
            speak("Please tell me the name of your favorite song.")
    elif "play my favorite song" in query:
        if favorite_song:
            play_song_on_youtube(favorite_song, spoken_prefix="Playing your favorite:")
        else:
            speak("You haven't told me your favorite song yet.")
    elif "play" in query and "youtube" in query:
        song = re.sub(r"\bplay\b", "", query, count=1)
        song = re.sub(r"\b(?:on\s+)?youtube\b", "", song).strip()
        if song:
            play_song_on_youtube(song)
        else:
            speak("Please tell me which song to play on YouTube.")
    elif "exit" in query or "quit" in query:
        speak("Shutting down.", on_done=shutdown)
    else:
        speak("I'm not sure how to respond to that yet.")


# === Mic Controls ===
def reset_mic_button():
    mic_btn.configure(bg="#222", fg="white", text="🎤")


def toggle_listening():
    global listening
    if listening:
        listening = False
        reset_mic_button()
        return

    if voice_in_progress:
        return

    listening = True
    mic_btn.configure(bg="red", fg="white", text="🔴 Listening...")
    threading.Thread(target=run_voice, daemon=True).start()


def run_voice():
    global listening, voice_in_progress
    voice_in_progress = True
    try:
        query = take_command()
        if query and listening and not shutting_down:
            respond(query)
    finally:
        listening = False
        voice_in_progress = False
        schedule_ui(reset_mic_button)


# === Bottom Controls ===
controls_frame = tk.Frame(root, bg="black")
controls_frame.place(relx=0.5, rely=0.91, anchor="center")

mic_btn = tk.Button(
    controls_frame,
    text="🎤",
    font=("Consolas", 14),
    bg="#222",
    fg="white",
    command=toggle_listening,
    padx=20,
    pady=8,
    relief="flat",
    cursor="hand2",
)
mic_btn.pack(pady=(0, 8))

yt_frame = tk.Frame(controls_frame, bg="black")
yt_frame.pack()


def play_youtube_from_entry(_event=None):
    song = yt_entry.get().strip()
    if song:
        yt_entry.delete(0, tk.END)
        play_song_on_youtube(song)
    else:
        speak("Please type a song name first.")


yt_entry = tk.Entry(
    yt_frame,
    font=("Consolas", 12),
    width=38,
    bg="#111",
    fg="#00ffee",
    insertbackground="#00ffee",
    relief="flat",
    highlightthickness=1,
    highlightbackground="#005577",
    highlightcolor="#00ffee",
)
yt_entry.pack(side=tk.LEFT, ipady=4)
yt_entry.bind("<Return>", play_youtube_from_entry)

yt_button = tk.Button(
    yt_frame,
    text="▶ Play Song",
    font=("Consolas", 10, "bold"),
    bg="#222",
    fg="white",
    command=play_youtube_from_entry,
    padx=10,
    pady=4,
    relief="flat",
    cursor="hand2",
)
yt_button.pack(side=tk.LEFT, padx=(8, 0))

now_playing_var = tk.StringVar()
now_playing_label = tk.Label(
    controls_frame,
    textvariable=now_playing_var,
    font=("Consolas", 10, "bold"),
    fg="#ffaa00",
    bg="black",
)
now_playing_label.pack(pady=(6, 0))


# === System Monitor ===
system_stats_var = tk.StringVar()
system_stats_label = tk.Label(
    root,
    textvariable=system_stats_var,
    font=("Consolas", 10, "bold"),
    fg="#00ff99",
    bg="black",
)
system_stats_label.place(relx=0.02, rely=0.96, anchor="w")


def update_system_stats():
    if shutting_down:
        return
    try:
        cpu = psutil.cpu_percent()
        ram = psutil.virtual_memory().percent
        battery = psutil.sensors_battery()
        bat = f"{int(battery.percent)}%" if battery else "N/A"
        system_stats_var.set(f"🧠 CPU: {cpu}%   🧬 RAM: {ram}%   🔋 Battery: {bat}")
    except Exception:
        pass
    root.after(1000, update_system_stats)


# === Side Labels ===
tk.Label(
    root,
    text="USER",
    font=("Consolas", 12, "bold"),
    fg="#00ffee",
    bg="black",
).place(relx=0.165, rely=0.83, anchor="center")

tk.Label(
    root,
    text="JARVIS",
    font=("Consolas", 12, "bold"),
    fg="#ffaa00",
    bg="black",
).place(relx=0.835, rely=0.83, anchor="center")


# === Background Animation ===
def animate_background(frame=0):
    global last_hud_size
    if shutting_down:
        return

    w = hud_canvas.winfo_width()
    h = hud_canvas.winfo_height()

    if w > 1 and h > 1:
        if (w, h) != last_hud_size:
            last_hud_size = (w, h)
            for star in stars:
                star["x"] = random.randint(0, w)
                star["y"] = random.randint(0, h)
            render_chat()

        hud_canvas.delete("stars", "radar")
        for star in stars:
            star["y"] += star["speed"]
            if star["y"] > h:
                star["y"] = 0
                star["x"] = random.randint(0, w)
            hud_canvas.create_oval(
                star["x"],
                star["y"],
                star["x"] + star["size"],
                star["y"] + star["size"],
                fill="#005577",
                outline="",
                tags="stars",
            )

        cx, cy = w // 2, h // 2
        r = min(120, max(50, min(w // 8, h // 6)))
        sweep_angle = frame % 360
        hud_canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r, outline="#003366", width=2, tags="radar"
        )
        hud_canvas.create_arc(
            cx - r,
            cy - r,
            cx + r,
            cy + r,
            start=sweep_angle,
            extent=30,
            outline="#00ffee",
            width=3,
            style="arc",
            tags="radar",
        )
        for i in range(1, 4):
            ri = (r * i) // 3
            hud_canvas.create_oval(
                cx - ri,
                cy - ri,
                cx + ri,
                cy + ri,
                outline="#002244",
                width=1,
                tags="radar",
            )

        hud_canvas.tag_lower("radar")
        hud_canvas.tag_lower("stars")

    hud_canvas.after(60, animate_background, frame + 4)


# === Shutdown ===
def shutdown():
    global shutting_down, listening
    if shutting_down:
        return
    shutting_down = True
    listening = False
    tts_queue.put(None)
    try:
        root.destroy()
    except tk.TclError:
        pass


root.protocol("WM_DELETE_WINDOW", shutdown)


# === Launch ===
idle_wave("user", "#00ffee")
idle_wave("ai", "#ffaa00")
update_system_stats()
animate_background()
root.after(200, lambda: speak("JARVIS interface ready."))
root.mainloop()
