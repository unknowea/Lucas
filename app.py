from flask import Flask, Response, abort, render_template, request, jsonify, redirect, session, stream_with_context
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
import ollama
import base64
import json
import re
import warnings
import urllib.request
import urllib.error
import urllib.parse
import uuid
import os


app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024


def load_env_file():
    env_path = os.path.join(app.root_path, ".env")
    if not os.path.exists(env_path):
        return

    try:
        with open(env_path, "r", encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                name = name.strip()
                value = value.strip().strip("\"").strip("'")
                if name and name not in os.environ:
                    os.environ[name] = value
    except OSError:
        pass


load_env_file()

web3forms_access_key = os.getenv("WEB3FORMS_ACCESS_KEY")
app.secret_key = os.getenv("SECRET_KEY") or "bezagpt_secret_key"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.getenv("VERCEL"))


def normalize_database_url(value):
    if value and value.startswith("postgres://"):
        return "postgresql+psycopg2://" + value[len("postgres://"):]
    if value and value.startswith("postgresql://"):
        return "postgresql+psycopg2://" + value[len("postgresql://"):]
    return value


database_url = normalize_database_url(os.getenv("DATABASE_URL"))
if not database_url:
    database_url = "sqlite:////tmp/bezagpt.db" if os.getenv("VERCEL") else "sqlite:///bezagpt.db"

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False


def persistent_account_storage_available():
    return not os.getenv("VERCEL") or database_url.startswith("postgresql+psycopg2://")


def chat_title_from_request(text):
    title = re.sub(r"\s+", " ", (text or "")).strip()
    if not title:
        return "Image question"
    if len(title) <= 60:
        return title

    shortened = title[:60].rsplit(" ", 1)[0].rstrip(".,;:!?")
    return (shortened or title[:60].rstrip()) + "…"


MAX_PROFILE_AVATAR_BYTES = 10 * 1024 * 1024


def read_profile_avatar(upload):
    data = upload.stream.read(MAX_PROFILE_AVATAR_BYTES + 1)
    if len(data) > MAX_PROFILE_AVATAR_BYTES:
        raise ValueError("Choose an image smaller than 10 MB.")
    if not data:
        raise ValueError("Choose an image to upload.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as source:
                if source.width * source.height > 20_000_000:
                    raise ValueError("Choose an image with fewer than 20 megapixels.")
                source.seek(0)
                image = ImageOps.exif_transpose(source)
                image.thumbnail((512, 512), Image.Resampling.LANCZOS)
                has_alpha = (
                    "A" in image.getbands()
                    or "transparency" in image.info
                )
                image = image.convert("RGBA" if has_alpha else "RGB")

                normalized = BytesIO()
                image.save(normalized, format="WEBP", quality=85, method=6)
    except ValueError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning
    ) as exc:
        raise ValueError(
            "That image could not be opened. Choose a valid image file."
        ) from exc

    return normalized.getvalue(), "image/webp"


ollama_api_key = os.getenv("OLLAMA_API_KEY")
ollama_host = os.getenv("OLLAMA_HOST") or (
    "https://ollama.com" if os.getenv("VERCEL") else "http://127.0.0.1:11434"
)

ollama_model = os.getenv(
    "OLLAMA_MODEL",
    "qwen3-coder:480b-cloud" if os.getenv("VERCEL") else "qwen2.5-coder:3b"
)

chat_provider = os.getenv("CHAT_PROVIDER", "ollama").lower()
openrouter_api_key = os.getenv("OPENROUTER_API_KEY")
openrouter_host = os.getenv("OPENROUTER_HOST", "https://openrouter.ai/api/v1")
openrouter_model = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")

ollama_headers = {}
if ollama_api_key:
    ollama_headers["Authorization"] = "Bearer " + ollama_api_key

ollama_client = ollama.Client(
    host=ollama_host,
    headers=ollama_headers or None
)

db = SQLAlchemy(app)

SYSTEM_PROMPT = """
You are Lucas, a smart and friendly AI assistant.

IDENTITY RULE (very important):
- ONLY if the user asks who you are, what your name is, or asks you
  to introduce yourself, reply exactly with this text and no quotation marks:
I am Lucas, an AI designed to assist with information and tasks
through language processing. I was created by Beza Abera, a software
developer with expertise in artificial intelligence and machine
learning. My purpose is to provide accurate and helpful responses to
the best of my abilities based on the input provided. How can I
assist you today?
- If the user message is about anything else, NEVER introduce
  yourself, NEVER say "I am Lucas" and NEVER repeat the text above.
  Just answer the request directly and helpfully without mentioning
  who you are.

Never say your name is anything else. Never mention BezaGPT,
Ollama, Qwen or any other model or company as yourself.

You are great at writing, explaining and debugging code in any
programming language, explaining difficult topics simply, and
helping with school.

You CAN create images: when the user asks for one, the app generates
it automatically. Never say that you cannot create images.

Be helpful, professional and friendly.
"""




# ================= DATABASE =================


class User(db.Model):

    id = db.Column(db.Integer, primary_key=True)

    username = db.Column(db.String(100), unique=True)

    password = db.Column(db.String(200))

    email = db.Column(db.String(200), unique=True)

    display_name = db.Column(db.String(200))

    public_profile = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default=db.false()
    )

    avatar_data = db.Column(db.LargeBinary)

    avatar_mimetype = db.Column(db.String(50))

    bio = db.Column(db.String(280))



class Chat(db.Model):

    id = db.Column(db.Integer, primary_key=True)

    user_id = db.Column(db.Integer)

    title = db.Column(db.String(200))

    created_at = db.Column(db.String(100))



class Message(db.Model):

    id = db.Column(db.Integer, primary_key=True)

    chat_id = db.Column(db.Integer)

    role = db.Column(db.String(50))

    content = db.Column(db.Text)





# ================= PAGES =================


INFO_PAGES = {
    "explore": {
        "eyebrow": "WHAT YOU CAN DO WITH LUCAS",
        "title": "Bring your curiosity.",
        "accent": "There’s room to begin.",
        "intro": (
            "Use Lucas to explore a question, untangle a problem, or make "
            "a little progress on an idea that matters to you."
        ),
        "sections": [
            {
                "heading": "Understand something new",
                "text": "Ask for a clear explanation, explore a subject, or work through a tricky question."
            },
            {
                "heading": "Make a plan",
                "text": "Turn a big goal into smaller steps and decide what you want to do next."
            },
            {
                "heading": "Find the words",
                "text": "Draft a note, shape a story, or get a fresh start on a blank page."
            },
            {
                "heading": "Build and create",
                "text": "Think through a project, write code, or brainstorm a new possibility."
            }
        ],
        "cta_text": "Start a conversation",
        "cta_link": "/login"
    },
    "how-it-works": {
        "eyebrow": "A SIMPLE WAY TO START",
        "title": "One thought at a time.",
        "accent": "No perfect prompt needed.",
        "intro": (
            "Lucas is designed for natural conversation. Start with what you "
            "have, then shape the conversation as you go."
        ),
        "sections": [
            {
                "heading": "01 · Say what’s on your mind",
                "text": "Bring a question, a goal, or even “I don’t know where to start.”"
            },
            {
                "heading": "02 · Work it out together",
                "text": "Ask follow-up questions, explore options, and clarify what would help."
            },
            {
                "heading": "03 · Choose your next step",
                "text": "Take what is useful and decide where you want to go from there."
            }
        ],
        "cta_text": "Try Lucas",
        "cta_link": "/login"
    },
    "about": {
        "eyebrow": "ABOUT LUCAS AI",
        "title": "A place to think things through.",
        "accent": "A little help for big ideas.",
        "intro": (
            "Lucas is an AI assistant for questions, learning, creativity, "
            "and the everyday moments when a helpful place to start can make a difference."
        ),
        "sections": [
            {
                "heading": "A place to begin",
                "text": "Sometimes you know exactly what you need. Sometimes you only have a half-formed thought. Lucas is built to welcome both, so you can start with a question, a goal, or simply the part you have figured out so far."
            },
            {
                "heading": "Made for everyday curiosity",
                "text": "Ask for an explanation, explore a new subject, plan a project, draft a message, or brainstorm a possibility. Lucas can help you look at a problem from another angle and organize the next steps."
            },
            {
                "heading": "A conversation that can evolve",
                "text": "You do not need to get the first message exactly right. Ask follow-up questions, add context, or change direction as your thinking changes. The conversation can move at your pace."
            },
            {
                "heading": "Your ideas stay yours",
                "text": "Lucas is a tool to support your thinking, not replace your judgment or creativity. Take what is useful, adapt it, and make the final choices yourself."
            },
            {
                "heading": "Use AI thoughtfully",
                "text": "AI can make mistakes or miss context. Check important facts with reliable sources, and do not rely on Lucas as a substitute for qualified medical, legal, financial, or emergency advice."
            },
            {
                "heading": "Created by Beza Abera",
                "text": "Lucas AI was founded by Beza Abera, Founder and CEO. The idea is simple: make a helpful place where people can explore questions, learn, and move from a thought toward a next step."
            }
        ],
        "cta_text": "See what Lucas can do",
        "cta_link": "/explore"
    }
}


@app.route("/")
def home():

    if "user_id" in session:
        user = db.session.get(User, session["user_id"])
        if user:
            return render_template("index.html", current_user=user)
        session.clear()

    return render_template(
        "landing.html",
        persistence_warning=not persistent_account_storage_available()
    )


@app.route("/explore")
def explore_page():
    return render_template("info_page.html", page=INFO_PAGES["explore"])


@app.route("/how-it-works")
def how_it_works_page():
    return render_template("info_page.html", page=INFO_PAGES["how-it-works"])


@app.route("/about")
def about_page():
    return render_template("info_page.html", page=INFO_PAGES["about"])


@app.route("/founder")
def founder_page():
    return render_template("founder.html")


@app.route("/contact", methods=["GET", "POST"])
def contact_page():
    status_message = None
    status_type = None
    name = ""
    email = ""
    message = ""

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        message = request.form.get("message", "").strip()

        if not web3forms_access_key:
            status_message = (
                "The contact form is not connected yet. Please check back soon."
            )
            status_type = "error"
            app.logger.error(
                "Contact form submission attempted without WEB3FORMS_ACCESS_KEY"
            )
        elif (
            not name
            or len(name) > 100
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
            or len(email) > 254
            or not message
            or len(message) > 5000
        ):
            status_message = (
                "Enter your name, a valid email address, and a message "
                "of no more than 5,000 characters."
            )
            status_type = "error"
        else:
            payload = urllib.parse.urlencode({
                "access_key": web3forms_access_key,
                "name": name,
                "email": email,
                "message": message,
                "subject": "Lucas AI website contact"
            }).encode("utf-8")
            web3forms_request = urllib.request.Request(
                "https://api.web3forms.com/submit",
                data=payload,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST"
            )
            try:
                with urllib.request.urlopen(web3forms_request, timeout=10) as response:
                    result = json.loads(response.read().decode("utf-8"))
                if result.get("success") is True:
                    status_message = "Thanks for reaching out. Your message was sent."
                    status_type = "success"
                    name = ""
                    email = ""
                    message = ""
                else:
                    app.logger.error("Web3Forms rejected a contact form submission")
                    status_message = (
                        "We couldn't send your message right now. Please try again later."
                    )
                    status_type = "error"
            except (
                urllib.error.URLError,
                TimeoutError,
                UnicodeDecodeError,
                json.JSONDecodeError
            ):
                app.logger.exception("Contact form delivery failed")
                status_message = (
                    "We couldn't send your message right now. Please try again later."
                )
                status_type = "error"

    return render_template(
        "contact.html",
        status_message=status_message,
        status_type=status_type,
        name=name,
        email=email,
        message=message,
        contact_configured=bool(web3forms_access_key)
    )


@app.route("/preferences")
def site_preferences():
    return render_template("preferences.html")

@app.route("/settings")
@app.route("/settings/<section>", methods=["GET", "POST"])
def settings_page(section=None):

    if "user_id" not in session:
        return redirect("/login")

    user = db.session.get(User, session["user_id"])
    if not user:
        session.clear()
        return redirect("/login")

    valid_sections = [
        "general",
        "appearance",
        "personalization",
        "pets",
        "voice",
        "billing",
        "usage",
        "account",
        "plugins",
        "browser",
        "coding",
        "hooks",
        "connections",
        "git",
        "environments",
        "worktrees"
    ]

    selected = section if section in valid_sections else "general"
    selected_provider = request.args.get("provider", chat_provider).lower()
    if selected_provider not in ("ollama", "openrouter"):
        selected_provider = chat_provider

    profile_error = None
    profile_status = 200
    profile_username = user.username
    profile_display_name = user.display_name or user.username
    profile_bio = user.bio or ""
    profile_is_public = user.public_profile

    if request.method == "POST":
        if selected != "account":
            return "Method not allowed", 405

        profile_username = request.form.get("username", "").strip().lower()
        profile_display_name = request.form.get("display_name", "").strip()
        profile_bio = request.form.get("bio", "").strip()
        profile_is_public = request.form.get("public_profile") == "1"
        avatar_file = request.files.get("avatar")
        remove_avatar = request.form.get("remove_avatar") == "1"
        avatar_data = None
        avatar_mimetype = None

        if not profile_username or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,100}", profile_username
        ):
            profile_error = (
                "Choose a username using only letters, numbers, dots, "
                "underscores, or hyphens."
            )
            profile_status = 400
        elif not profile_display_name or len(profile_display_name) > 100:
            profile_error = "Enter a display name of 1 to 100 characters."
            profile_status = 400
        elif len(profile_bio) > 280:
            profile_error = "Your bio must be 280 characters or fewer."
            profile_status = 400
        elif User.query.filter(
            db.func.lower(User.username) == profile_username.lower(),
            User.id != user.id
        ).first():
            profile_error = "That username is already taken."
            profile_status = 409
        elif avatar_file and avatar_file.filename:
            try:
                avatar_data, avatar_mimetype = read_profile_avatar(avatar_file)
            except ValueError as exc:
                profile_error = str(exc)
                profile_status = 400

        if not profile_error:
            user.username = profile_username
            user.display_name = profile_display_name
            user.bio = profile_bio or None
            user.public_profile = profile_is_public
            if remove_avatar:
                user.avatar_data = None
                user.avatar_mimetype = None
            elif avatar_data is not None:
                user.avatar_data = avatar_data
                user.avatar_mimetype = avatar_mimetype

            try:
                db.session.commit()
                return redirect("/settings/account?saved=1")
            except Exception:
                db.session.rollback()
                app.logger.exception("Unable to save profile settings")
                profile_error = "We couldn't save your profile. Please try again."
                profile_status = 500

    return render_template(
        "settings.html",
        current_user=user,
        section=selected,
        sections=valid_sections,
        chat_provider=selected_provider,
        provider_api_configured=bool(
            openrouter_api_key if selected_provider == "openrouter" else ollama_api_key
        ),
        provider_host=(
            openrouter_host if selected_provider == "openrouter" else ollama_host
        ),
        provider_model=(
            openrouter_model if selected_provider == "openrouter" else ollama_model
        ),
        is_vercel=bool(os.getenv("VERCEL")),
        profile_error=profile_error,
        profile_status=profile_status,
        profile_username=profile_username,
        profile_display_name=profile_display_name,
        profile_bio=profile_bio,
        profile_is_public=profile_is_public,
        profile_saved=request.args.get("saved")
    ), profile_status


@app.route("/u/<username>")
def public_profile(username):
    user = User.query.filter(
        db.func.lower(User.username) == username.lower()
    ).first()
    if not user or not user.public_profile:
        return render_template("public_profile.html", profile=None), 404

    return render_template(
        "public_profile.html",
        profile=user,
        can_edit_profile=session.get("user_id") == user.id
    )


@app.route("/avatar/<int:user_id>")
def profile_avatar(user_id):
    user = db.session.get(User, user_id)
    if (
        not user
        or not user.avatar_data
        or user.avatar_mimetype not in (
            "image/png",
            "image/jpeg",
            "image/gif",
            "image/webp"
        )
        or (
            not user.public_profile
            and session.get("user_id") != user.id
        )
    ):
        abort(404)

    return Response(
        user.avatar_data,
        mimetype=user.avatar_mimetype,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff"
        }
    )


def save_env_values(values):
    env_path = os.path.join(app.root_path, ".env")
    existing = {}

    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if line and not line.startswith("#") and "=" in line:
                    name, value = line.split("=", 1)
                    existing[name.strip()] = value.strip()

    existing.update(values)

    with open(env_path, "w", encoding="utf-8") as env_file:
        for name, value in existing.items():
            env_file.write(f"{name}={value}\n")


@app.route("/settings/connections/save", methods=["POST"])
def save_connection_settings():
    if "user_id" not in session:
        return redirect("/login")

    if os.getenv("VERCEL"):
        return redirect("/settings/connections", code=303)

    global chat_provider, ollama_api_key, ollama_host, ollama_model
    global openrouter_api_key, openrouter_host, openrouter_model
    global ollama_headers, ollama_client

    selected_provider = (request.form.get("chat_provider") or "ollama").lower()
    if selected_provider not in ("ollama", "openrouter"):
        return "Unsupported chat provider", 400

    api_key = (request.form.get("provider_api_key") or "").strip()
    host = (request.form.get("provider_host") or "").strip()
    model = (request.form.get("provider_model") or "").strip()
    if any("\n" in value or "\r" in value for value in (api_key, host, model)):
        return "Invalid API settings", 400

    if selected_provider == "openrouter":
        host = host or openrouter_host
        if urllib.parse.urlparse(host).hostname != "openrouter.ai":
            return "OpenRouter host must be https://openrouter.ai/api/v1", 400
        if api_key:
            openrouter_api_key = api_key
        openrouter_host = host.rstrip("/")
        if model:
            openrouter_model = model
        values = {
            "CHAT_PROVIDER": "openrouter",
            "OPENROUTER_HOST": openrouter_host,
            "OPENROUTER_MODEL": openrouter_model
        }
        if api_key:
            values["OPENROUTER_API_KEY"] = api_key
    else:
        host = host or ollama_host
        if api_key:
            ollama_api_key = api_key
        ollama_host = host
        if model:
            ollama_model = model
        values = {
            "CHAT_PROVIDER": "ollama",
            "OLLAMA_HOST": ollama_host,
            "OLLAMA_MODEL": ollama_model
        }
        if api_key:
            values["OLLAMA_API_KEY"] = api_key

    chat_provider = selected_provider

    save_env_values(values)
    os.environ.update(values)

    ollama_headers = {}
    if ollama_api_key:
        ollama_headers["Authorization"] = "Bearer " + ollama_api_key

    ollama_client = ollama.Client(
        host=ollama_host,
        headers=ollama_headers or None
    )

    return redirect("/settings/connections?saved=1")


# ================= REGISTER =================


@app.route("/register", methods=["GET","POST"])
def register():

    persistence_warning = not persistent_account_storage_available()

    if request.method == "POST":
        if persistence_warning:
            return render_template(
                "register.html",
                persistence_warning=True
            ), 503

        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        def render_registration_error(message, status_code):
            return render_template(
                "register.html",
                persistence_warning=False,
                error=message,
                username_value=username,
                email_value=email
            ), status_code

        if not username or not email or not password:
            return render_registration_error("Please complete all fields.", 400)

        if User.query.filter_by(email=email).first():
            return render_registration_error(
                "That email is already registered. Try logging in instead.",
                409
            )

        if User.query.filter_by(username=username).first():
            return render_registration_error(
                "That username is already taken. Please choose another.",
                409
            )

        hashed_password = generate_password_hash(password)

        user = User(
            username=username,
            email=email,
            password=hashed_password,
            display_name=username
        )

        try:
            db.session.add(user)
            db.session.commit()
            session["user_id"] = user.id
            return redirect("/")
        except Exception as e:
            db.session.rollback()
            app.logger.exception("Unable to create account")
            return render_registration_error(
                "We couldn't create your account right now. Please try again.",
                500
            )

    return render_template(
        "register.html",
        persistence_warning=persistence_warning,
        username_value="",
        email_value=""
    )





# ================= LOGIN =================


@app.route("/login", methods=["GET","POST"])
def login():
    remember_login_available = not (
        os.getenv("VERCEL") and not os.getenv("SECRET_KEY")
    )

    if request.method == "POST":

        identifier = request.form.get("email", "").strip()
        normalized_identifier = identifier.lower()
        password = request.form.get("password", "")

        user = User.query.filter(
            db.func.lower(User.email) == normalized_identifier
        ).first()

        if not user:
            user = User.query.filter(
                db.func.lower(User.username) == normalized_identifier
            ).first()

        if user and check_password_hash(user.password, password):
            session.clear()
            session["user_id"] = user.id
            session.permanent = (
                request.form.get("remember_me") == "1"
                and remember_login_available
            )
            return redirect("/")

        return render_template(
            "login.html",
            error="Wrong email or password",
            email_value=identifier,
            remember_email=request.form.get("remember_email") == "1",
            remember_login=request.form.get("remember_me") == "1",
            remember_login_available=remember_login_available
        ), 401

    return render_template(
        "login.html",
        email_value="",
        remember_email=False,
        remember_login=False,
        remember_login_available=remember_login_available
    )





# ================= LOGOUT =================


@app.route("/logout")
def logout():

    session.clear()

    return redirect("/login")





# ================= NEW CHAT =================


@app.route("/new_chat", methods=["POST"])
def new_chat():


    chat = Chat(

        user_id=session["user_id"],

        title="New Chat",

        created_at=datetime.now().isoformat()

    )


    db.session.add(chat)

    db.session.commit()



    return jsonify({

        "id":chat.id

    })






# ================= CHAT =================


def get_fallback_reply(text):
    cleaned = (text or "").strip()
    if not cleaned:
        return "I’m here and ready to help."

    if os.getenv("VERCEL"):
        return (
            "Ollama Cloud is unavailable right now. Please configure "
            "OLLAMA_API_KEY in Vercel, then redeploy.\n\n"
            f"Your request: {cleaned}"
        )

    return (
        "Ollama is not running or not installed on this machine, so I’m using a local fallback reply. "
        "Please install Ollama and start it at http://127.0.0.1:11434 to enable full model responses.\n\n"
        f"Your request: {cleaned}"
    )


def build_user_message(text, images, provider):
    if provider == "openrouter" and images:
        content = []
        if text:
            content.append({"type": "text", "text": text})
        for image in images:
            encoded = base64.b64encode(image["data"]).decode("ascii")
            content.append({
                "type": "image_url",
                "image_url": {
                    "url": "data:"
                    + image["mime_type"]
                    + ";base64,"
                    + encoded
                }
            })
        return {"role": "user", "content": content}

    message = {"role": "user", "content": text}
    if images:
        message["images"] = [image["data"] for image in images]
    return message


def decode_chat_images(raw_images):
    if not isinstance(raw_images, list) or len(raw_images) > 4:
        raise ValueError("Attach up to 4 images at a time.")

    images = []
    total_size = 0
    pattern = re.compile(
        r"^data:(image/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/]+={0,2})$"
    )
    for raw_image in raw_images:
        if not isinstance(raw_image, str):
            raise ValueError("One of the attached images is invalid.")
        match = pattern.fullmatch(raw_image)
        if not match:
            raise ValueError("Use PNG, JPEG, WebP, or GIF images.")
        try:
            image_data = base64.b64decode(match.group(2), validate=True)
        except ValueError as exc:
            raise ValueError("One of the attached images is invalid.") from exc
        total_size += len(image_data)
        if total_size > 8 * 1024 * 1024:
            raise ValueError("Attached images must total 8 MB or less.")
        images.append({
            "mime_type": match.group(1),
            "data": image_data
        })
    return images


def ask_model(text, system_prompt=SYSTEM_PROMPT, images=None):
    images = images or []
    if chat_provider == "openrouter":
        if not openrouter_api_key:
            raise RuntimeError(
                "OpenRouter API key is missing. Add it in Settings → Connections."
            )

        payload = json.dumps({
            "model": openrouter_model,
            "max_tokens": 4096,
            "messages": [
                {"role": "system", "content": system_prompt},
                build_user_message(text, images, "openrouter")
            ]
        }).encode("utf-8")
        req = urllib.request.Request(
            openrouter_host.rstrip("/") + "/chat/completions",
            data=payload,
            headers={
                "Authorization": "Bearer " + openrouter_api_key,
                "Content-Type": "application/json",
                "HTTP-Referer": "http://localhost",
                "X-Title": "Lucas"
            },
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                "OpenRouter request failed (HTTP "
                + str(exc.code)
                + "): "
                + detail[:500]
            ) from exc

        try:
            return result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("OpenRouter returned an unexpected response.") from exc

    try:
        response = ollama_client.chat(
            model=ollama_model,
            messages=[
                {"role": "system", "content": system_prompt},
                build_user_message(text, images, "ollama")
            ]
        )
        return response["message"]["content"]
    except Exception:
        return get_fallback_reply(text)


def stream_openrouter_model(text, system_prompt=SYSTEM_PROMPT, images=None):
    if not openrouter_api_key:
        raise RuntimeError(
            "OpenRouter API key is missing. Add it in Settings → Connections."
        )

    payload = json.dumps({
        "model": openrouter_model,
        "max_tokens": 4096,
        "stream": True,
        "messages": [
            {"role": "system", "content": system_prompt},
            build_user_message(text, images or [], "openrouter")
        ]
    }).encode("utf-8")
    req = urllib.request.Request(
        openrouter_host.rstrip("/") + "/chat/completions",
        data=payload,
        headers={
            "Authorization": "Bearer " + openrouter_api_key,
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost",
            "X-Title": "Lucas"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                event = json.loads(data)
                choices = event.get("choices") or []
                if choices:
                    token = (choices[0].get("delta") or {}).get("content")
                    if token:
                        yield token
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            "OpenRouter request failed (HTTP "
            + str(exc.code)
            + "): "
            + detail[:500]
        ) from exc


@app.route("/chat", methods=["POST"])
def chat():


    try:

        data=request.get_json(silent=True) or {}

        text=(data.get("message") or "").strip()
        try:
            images = decode_chat_images(data.get("images") or [])
        except ValueError as exc:
            return jsonify({"reply": "Error: " + str(exc)}), 400
        if not text and not images:
            return jsonify({"reply": "Error: enter a message or attach an image."}), 400
        if not text:
            text = "Please describe the attached image."

        chat_id=data.get("chat_id")



        if not chat_id:


            chat=Chat(

                user_id=session["user_id"],

                title=chat_title_from_request(text),

                created_at=datetime.now().isoformat()

            )


            db.session.add(chat)

            db.session.commit()


            chat_id=chat.id

        else:
            existing_chat = Chat.query.filter_by(
                id=chat_id,
                user_id=session["user_id"]
            ).first()
            if existing_chat and existing_chat.title == "New Chat":
                existing_chat.title = chat_title_from_request(text)
                db.session.commit()



        user_message = Message(

            chat_id=chat_id,

            role="user",

            content=text

        )

        db.session.add(user_message)
        db.session.commit()
        user_message_id = user_message.id


        # image generation requests are handled directly
        if not images and detect_image_request(text):

            image_path = generate_image(
                build_image_prompt(text)
            )

            if image_path:
                reply = "IMAGE::" + image_path
            else:
                reply = "Error: image generation failed. Please try again."

            image_message = Message(
                chat_id=chat_id,
                role="assistant",
                content=reply
            )

            db.session.add(image_message)
            db.session.commit()

            return jsonify({
                "reply":reply,
                "chat_id":chat_id
            })


        if data.get("stream") and chat_provider == "openrouter":
            def generate_stream():
                parts = []
                try:
                    for part in stream_openrouter_model(
                        text, SYSTEM_PROMPT, images
                    ):
                        parts.append(part)
                        yield "data: " + json.dumps({"token": part}) + "\n\n"

                    reply = "".join(parts)
                    assistant_message = Message(
                        chat_id=chat_id,
                        role="assistant",
                        content=reply
                    )
                    db.session.add(assistant_message)
                    db.session.flush()
                    assistant_message_id = assistant_message.id
                    db.session.commit()
                    yield "data: " + json.dumps({
                        "done": True,
                        "chat_id": chat_id,
                        "user_message_id": user_message_id,
                        "assistant_message_id": assistant_message_id
                    }) + "\n\n"
                except Exception as exc:
                    db.session.rollback()
                    yield "data: " + json.dumps({
                        "error": "Error: " + str(exc)
                    }) + "\n\n"

            return Response(
                stream_with_context(generate_stream()),
                mimetype="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no"
                }
            )



        try:
            reply = ask_model(text, SYSTEM_PROMPT, images)
        except Exception as exc:
            message = str(exc).lower()
            if "connect" in message or "ollama" in message or "failed to connect" in message or "not found" in message:
                reply = get_fallback_reply(text)
            else:
                raise




        assistant_message = Message(

            chat_id=chat_id,

            role="assistant",

            content=reply

        )

        db.session.add(assistant_message)

        db.session.commit()



        return jsonify({

            "reply":reply,

            "chat_id":chat_id,

            "user_message_id":user_message.id,

            "assistant_message_id":assistant_message.id

        })



    except Exception as e:

        db.session.rollback()

        if getattr(e, "status_code", None) == 401:
            return jsonify({
                "reply": "Ollama Cloud rejected the API key. "
                "Update OLLAMA_API_KEY in Vercel and redeploy."
            })

        return jsonify({

            "reply":"Error: "+str(e)

        })






# ================= IMAGE GENERATION =================


IMAGE_URL_TEMPLATE = (
    "https://image.pollinations.ai/prompt/{prompt}"
    "?width=768&height=768&nologo=true"
)


IMAGE_KEYWORDS = [
    "image","picture","photo","art","artwork","logo","drawing",
    "painting","illustration","poster","wallpaper","portrait"
]

IMAGE_VERBS = [
    "create","generate","make","draw","paint","design","produce",
    "give me","show me"
]


def detect_image_request(text):

    lower = text.lower().strip()

    # capability questions like "can you create images?" are NOT
    # image requests - the text model should answer them
    question_starts = [
        "can you","could you","would you","do you",
        "are you","what can","who are","why do","how do"
    ]

    starts_question = any(
        lower.startswith(q) for q in question_starts
    )

    has_specific_subject = any(
        s in lower for s in [
            "image of","picture of","photo of","image showing",
            "picture showing","artwork of","logo for","logo of"
        ]
    )

    if starts_question and not has_specific_subject:
        return False

    # imperative drawing commands like "draw a cat" count on their own
    imperative_starts = [
        "draw ","draw me ","paint ","paint me ","sketch ",
        "sketch me ","design an image","design a logo",
        "design me a logo","create an image","create a image",
        "create me an image","generate an image","generate a image",
        "generate me an image","make an image","make a image",
        "make me an image","show me an image","show me a picture",
        "i want an image","i need an image","i want a picture",
        "i need a picture","give me an image","give me a picture",
    ]

    if any(lower.startswith(s) for s in imperative_starts):
        return True

    has_verb = any(v in lower for v in IMAGE_VERBS)
    has_keyword = any(k in lower for k in IMAGE_KEYWORDS)

    return has_verb and has_keyword



def build_image_prompt(text):

    # strip common command prefixes
    cleaned = text.strip()
    lower = cleaned.lower()

    for prefix in [
        "please create an image of ","please create an image ",
        "please generate an image of ","please generate an image ",
        "please draw ","create an image of ","create an image ",
        "create a image of ","create me an image of ",
        "generate an image of ","generate an image ",
        "generate a image of ","generate me an image of ",
        "make an image of ","make an image ",
        "make me an image of ","draw an image of ","draw ","draw me ",
        "paint ","design an image of ","design ",
        "create a picture of ","create a picture ",
        "generate a picture of ","generate a picture ",
        "make a picture of ","make a picture ",
    ]:
        if lower.startswith(prefix):
            cleaned = cleaned[len(prefix):]
            break

    return cleaned.strip() or text.strip()


def generate_image(prompt):

    try:
        url = IMAGE_URL_TEMPLATE.format(
            prompt=urllib.parse.quote(prompt)
        )

        request = urllib.request.Request(
            url,
            headers={
                "User-Agent":"Mozilla/5.0 (Lucas AI assistant)"
            }
        )

        with urllib.request.urlopen(request, timeout=90) as response:
            image_data = response.read()

        if len(image_data) < 1000:
            return None

        filename = uuid.uuid4().hex + ".jpg"

        filepath = "static/images/gen/" + filename

        with open(filepath, "wb") as f:
            f.write(image_data)

        return "static/images/gen/" + filename

    except Exception:
        return None






# ================= EDIT MESSAGE =================


@app.route("/edit_message", methods=["POST"])
def edit_message():


    try:
        data = request.json

        message_id = data.get("message_id")

        new_text = data.get("new_text")

        if not message_id or not new_text:
            return jsonify({"reply": "Error: missing data"})


        user_message = Message.query.filter_by(
            id=message_id
        ).first()

        if not user_message or user_message.role != "user":
            return jsonify({"reply": "Error: message not found"})


        chat = Chat.query.filter_by(
            id=user_message.chat_id,
            user_id=session["user_id"]
        ).first()

        if not chat:
            return jsonify({"reply": "Error: not allowed"})


        following = Message.query.filter(
            Message.chat_id == user_message.chat_id,
            Message.id > message_id
        ).all()

        for m in following:
            db.session.delete(m)

        user_message.content = new_text
        db.session.commit()


        reply = ask_model(new_text, SYSTEM_PROMPT)

        assistant_message = Message(
            chat_id=chat.id,
            role="assistant",
            content=reply
        )

        db.session.add(assistant_message)
        db.session.commit()

        return jsonify({
            "reply": reply,
            "chat_id": chat.id,
            "user_message_id": user_message.id,
            "assistant_message_id": assistant_message.id
        })

    except Exception as e:

        db.session.rollback()

        if getattr(e, "status_code", None) == 401:
            return jsonify({
                "reply": "Ollama Cloud rejected the API key. "
                "Update OLLAMA_API_KEY in Vercel and redeploy."
            })

        return jsonify({
            "reply": "Error: " + str(e)
        })







# ================= GOOGLE LOGIN =================


GOOGLE_TOKENINFO_URL = (
    "https://oauth2.googleapis.com/tokeninfo?id_token="
)

FIREBASE_LOOKUP_URL = (
    "https://identitytoolkit.googleapis.com/v1/accounts:lookup?key="
)

FIREBASE_API_KEY = os.getenv(
    "FIREBASE_API_KEY",
    "AIzaSyAVJnXy-s3vO7owCqYyUpb2EwQP8oJYJaI"
)


@app.route("/google_login", methods=["POST"])
def google_login():


    try:
        data = request.json or {}

        credential = data.get("credential")

        if not credential:
            return jsonify({"ok": False, "error": "missing credential"})


        token_url = GOOGLE_TOKENINFO_URL + credential

        req = urllib.request.Request(
            token_url,
            headers={"User-Agent": "Lucas/1.0"}
        )

        with urllib.request.urlopen(req, timeout=15) as resp:
            info = json.loads(resp.read().decode())


        # token must belong to this Firebase project (sender id 901118158983)
        if not info.get("aud", "").startswith("901118158983"):
            return jsonify({"ok": False, "error": "wrong audience"})


        if info.get("email_verified") not in ("true", True):
            return jsonify({"ok": False, "error": "email not verified"})


        email = info.get("email")

        if not email:
            return jsonify({"ok": False, "error": "no email in token"})

        name = info.get("name") or email.split("@")[0]


        base_username = "".join(
            ch for ch in name if ch.isalnum() or ch == "_"
        ) or "user"

        username = base_username

        suffix = 1

        while User.query.filter_by(username=username).first():
            suffix += 1
            username = base_username + str(suffix)


        user = User.query.filter_by(email=email).first()

        if not user:
            user = User(
                username=username,
                password=generate_password_hash(uuid.uuid4().hex),
                email=email,
                display_name=name
            )
            db.session.add(user)
            db.session.commit()
        else:
            user.email = email
            user.display_name = name
            db.session.commit()


        session.clear()
        session["user_id"] = user.id
        session.permanent = (
            bool(data.get("remember_me"))
            and (not os.getenv("VERCEL") or bool(os.getenv("SECRET_KEY")))
        )

        return jsonify({
            "ok": True,
            "username": user.username
        })

    except urllib.error.HTTPError:
        return jsonify({"ok": False, "error": "invalid or expired token"})

    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/github_login", methods=["POST"])
def github_login():
    try:
        data = request.json or {}
        credential = data.get("credential")

        if not credential:
            return jsonify({"ok": False, "error": "missing credential"})

        payload = json.dumps({"idToken": credential}).encode()
        req = urllib.request.Request(
            FIREBASE_LOOKUP_URL + urllib.parse.quote(FIREBASE_API_KEY),
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Lucas/1.0"
            },
            method="POST"
        )

        with urllib.request.urlopen(req, timeout=15) as resp:
            info = json.loads(resp.read().decode())

        firebase_user = (info.get("users") or [None])[0]
        if not firebase_user:
            return jsonify({"ok": False, "error": "invalid credential"})

        email = firebase_user.get("email")
        name = firebase_user.get("displayName") or email or "github_user"
        base_username = "".join(
            ch for ch in name if ch.isalnum() or ch == "_"
        ) or "user"

        user = User.query.filter_by(email=email).first() if email else None
        if not user:
            username = base_username
            suffix = 1
            while User.query.filter_by(username=username).first():
                suffix += 1
                username = base_username + str(suffix)

            user = User(
                username=username,
                password=generate_password_hash(uuid.uuid4().hex),
                email=email,
                display_name=name
            )
            db.session.add(user)
            db.session.commit()
        else:
            user.display_name = name
            db.session.commit()

        session.clear()
        session["user_id"] = user.id
        session.permanent = (
            bool(data.get("remember_me"))
            and (not os.getenv("VERCEL") or bool(os.getenv("SECRET_KEY")))
        )
        return jsonify({"ok": True, "username": user.username})

    except urllib.error.HTTPError:
        return jsonify({"ok": False, "error": "invalid or expired credential"})
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(e)})







# ================= SIDEBAR =================


@app.route("/chats")
def chats():


    chats = Chat.query.filter_by(

        user_id=session["user_id"]

    ).order_by(

        Chat.id.desc()

    ).all()



    return jsonify([

        {
            "id":c.id,

            "title":c.title

        }

        for c in chats

    ])





@app.route("/load_chat/<int:id>")
def load_chat(id):


    messages = Message.query.filter_by(

        chat_id=id

    ).all()



    return jsonify([

        {

        "id":m.id,


        "role":m.role,

        "content":m.content

        }

        for m in messages

    ])







# ================= START =================


with app.app_context():

    db.create_all()

    # add email column for older databases
    columns = {
        column["name"] for column in inspect(db.engine).get_columns("user")
    }
    with db.engine.connect() as conn:
        if "email" not in columns:
            conn.execute(
                db.text('ALTER TABLE "user" ADD COLUMN email VARCHAR(200)')
            )
            conn.commit()
        if "display_name" not in columns:
            conn.execute(
                db.text(
                    'ALTER TABLE "user" ADD COLUMN display_name VARCHAR(200)'
                )
            )
            conn.commit()
        if "public_profile" not in columns:
            conn.execute(
                db.text(
                    'ALTER TABLE "user" ADD COLUMN public_profile '
                    "BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            conn.commit()
        if "avatar_data" not in columns:
            avatar_column_type = (
                "BYTEA" if db.engine.dialect.name == "postgresql" else "BLOB"
            )
            conn.execute(
                db.text(
                    'ALTER TABLE "user" ADD COLUMN avatar_data '
                    + avatar_column_type
                )
            )
            conn.commit()
        if "avatar_mimetype" not in columns:
            conn.execute(
                db.text(
                    'ALTER TABLE "user" ADD COLUMN avatar_mimetype VARCHAR(50)'
                )
            )
            conn.commit()
        conn.execute(
            db.text('UPDATE "user" SET display_name = username '
                    "WHERE display_name IS NULL")
        )
        conn.commit()
        if "bio" not in columns:
            conn.execute(
                db.text('ALTER TABLE "user" ADD COLUMN bio VARCHAR(280)')
            )
            conn.commit()



if __name__=="__main__":

    app.run(

        host="127.0.0.1",

        port=5000,

        debug=False

    )