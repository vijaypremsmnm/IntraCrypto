"""IntraCrypto:  python app.py   then open http://localhost:5050"""
import os

from flask import Flask, jsonify, render_template, request

from intracrypto.web import bp

app = Flask(__name__)
app.register_blueprint(bp)


@app.before_request
def local_only():
    """No login here, so only this computer's own page may call it (blocks other sites posting to localhost)."""
    if request.host.split(":")[0] not in ("localhost", "127.0.0.1"):
        return jsonify(ok=False, error="Open this app as http://localhost"), 403
    if request.method == "POST" and not request.is_json:
        return jsonify(ok=False, error="JSON requests only."), 415


@app.get("/")
def index():
    return render_template("index.html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5050)), threaded=True)
