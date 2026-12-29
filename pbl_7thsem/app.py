import os
import logging
import subprocess
import sys
from functools import wraps

from dotenv import load_dotenv
from flask import Flask, render_template, request, jsonify, session, redirect, url_for, flash
from authlib.integrations.flask_client import OAuth
from authlib.integrations.base_client.errors import OAuthError

from search import search_regulations, generate_rag_response, get_latest_regulations

load_dotenv()

log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

app = Flask(__name__, static_folder='statics')
app.secret_key = os.getenv("SECRET_KEY", "compliance_navigator_secret_key_testing")

# ---------------------------------------------------------------------------
# Google OAuth (Authlib)
# ---------------------------------------------------------------------------
oauth = OAuth(app)
google = oauth.register(
    name="google",
    client_id=os.getenv("GOOGLE_CLIENT_ID"),
    client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


def login_required(view):
    """Redirect page requests to /login; return 401 JSON for API requests."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user" not in session:
            if request.path.startswith("/api/"):
                return jsonify({"answer": "Please sign in to continue.", "sources": []}), 401
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


@app.before_request
def setup_default_plan():
    # Force default to 'Basic' on fresh server restarts for testing purposes
    if 'user_plan' not in session:
        session['user_plan'] = 'Basic'


# ---------------------------------------------------------------------------
# Public pages
# ---------------------------------------------------------------------------
@app.route("/")
def splash():
    return render_template("splash.html")


@app.route("/guide")
def guide():
    return render_template("guide.html")


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.route("/login")
def login():
    if "user" in session:
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/auth/google")
def google_login():
    if not os.getenv("GOOGLE_CLIENT_ID") or not os.getenv("GOOGLE_CLIENT_SECRET"):
        flash("Google sign-in is not configured. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to your .env file.")
        return redirect(url_for("login"))
    redirect_uri = url_for("google_callback", _external=True)
    return google.authorize_redirect(redirect_uri)


@app.route("/auth/google/callback")
def google_callback():
    try:
        token = google.authorize_access_token()
    except OAuthError as e:
        flash(f"Google sign-in failed: {e.description or e.error}")
        return redirect(url_for("login"))

    info = token.get("userinfo") or {}
    if not info.get("email"):
        flash("Google did not return an email address. Please try again.")
        return redirect(url_for("login"))

    session["user"] = {
        "name": info.get("name") or info["email"].split("@")[0],
        "email": info["email"],
        "picture": info.get("picture", ""),
    }
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()  # also resets the plan back to Basic on next request
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# App pages (login required)
# ---------------------------------------------------------------------------
@app.route("/dashboard")
@login_required
def dashboard():
    query = request.args.get("q", "").strip()
    authority = request.args.get("authority", "")
    category = request.args.get("category", "")
    doc_type = request.args.get("doc_type", "")
    year = request.args.get("year", "")

    results = search_regulations(
        query=query,
        authority=authority,
        category=category,
        doc_type=doc_type,
        year=year
    )

    return render_template(
        "dashboard.html",
        results=results,
        query=query,
        selected_authority=authority,
        selected_category=category,
        selected_doc_type=doc_type,
        selected_year=year,
        total_results=len(results),
        user_plan=session.get('user_plan', 'Basic'),
        user=session.get('user')
    )


@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    if request.method == "POST":
        session['user_plan'] = 'Pro'
        return redirect(url_for('dashboard'))

    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Mock Checkout - ComplianceNavigator</title>
        <script src="https://cdn.tailwindcss.com"></script>
    </head>
    <body class="bg-gray-100 h-screen flex items-center justify-center">
        <div class="bg-white p-8 rounded-2xl shadow-xl w-full max-w-md border border-gray-200">
            <h2 class="text-xl font-bold text-gray-900 mb-1">Stripe Secure Checkout</h2>
            <p class="text-xs text-gray-500 mb-6">Test Mode: Pro + AI Plan ($100)</p>

            <form method="POST" class="space-y-4">
                <div>
                    <label class="block text-xs font-bold text-gray-600 mb-1">Cardholder Name</label>
                    <input type="text" value="Compliance User" class="w-full border border-gray-300 rounded-lg p-2.5 text-sm outline-none bg-gray-50" required>
                </div>
                <div>
                    <label class="block text-xs font-bold text-gray-600 mb-1">Card Number</label>
                    <input type="text" value="4242 •••• •••• 4242" class="w-full border border-gray-300 rounded-lg p-2.5 text-sm outline-none bg-gray-50" required>
                </div>
                <div class="flex gap-4">
                    <div class="flex-1">
                        <label class="block text-xs font-bold text-gray-600 mb-1">Expiry</label>
                        <input type="text" value="12/28" class="w-full border border-gray-300 rounded-lg p-2.5 text-sm outline-none bg-gray-50" required>
                    </div>
                    <div class="flex-1">
                        <label class="block text-xs font-bold text-gray-600 mb-1">CVV</label>
                        <input type="text" value="888" class="w-full border border-gray-300 rounded-lg p-2.5 text-sm outline-none bg-gray-50" required>
                    </div>
                </div>
                <button type="submit" class="w-full bg-amber-400 hover:bg-amber-500 text-amber-950 font-bold py-3 rounded-lg text-sm transition shadow-md mt-4 cursor-pointer">Pay $100 & Activate Pro Plan</button>
            </form>
            <div class="mt-4 text-center">
                <a href="/dashboard" class="text-xs text-gray-500 hover:underline">Cancel & Return to Dashboard</a>
            </div>
        </div>
    </body>
    </html>
    """


# ---------------------------------------------------------------------------
# APIs (login required)
# ---------------------------------------------------------------------------
@app.route("/api/regulations/latest")
@login_required
def api_latest_regulations():
    return jsonify(get_latest_regulations())


@app.route("/api/chat", methods=["POST"])
@login_required
def chat_api():
    data = request.get_json() or {}
    user_query = data.get("query", "").strip()
    doc_id = data.get("doc_id", None)

    if session.get('user_plan', 'Basic') != 'Pro':
        return jsonify({"answer": "Please upgrade to the Pro Plan to access AI RAG Assistant features.", "sources": []}), 403

    if not user_query:
        return jsonify({"answer": "Please type a valid question.", "sources": []}), 400

    try:
        rag_output = generate_rag_response(user_query, doc_id)
    except Exception:
        app.logger.exception("RAG request failed")
        return jsonify({"answer": "Sorry, something went wrong while answering. Please try again.", "sources": []}), 500
    return jsonify(rag_output)


if __name__ == "__main__":
    print("🔄 Starting scraper.py in the background to update documents...")
    subprocess.Popen([sys.executable, "scraper.py"])
    print("🚀 ComplianceNavigator running on http://127.0.0.1:5000")
    app.run(debug=True, port=5000, use_reloader=False)