from flask import Flask, render_template, request, redirect, url_for, flash, session
import os
import pandas as pd
from db import CSVDb
from nlp2sql import NLtoSQL
from prompts import build_system_prompt
from sql_guard import is_safe_select
from dotenv import load_dotenv
import re

load_dotenv()
app = Flask(__name__)
# Mantener secret_key por seguridad de sesión/flash messages
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret")

# Cookies de sesión un poco más seguras en prod (Render)
IS_PROD = os.environ.get("RENDER", "").lower() in {"true", "1"} or os.environ.get("FLASK_ENV") == "production"
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_PROD,  # en HTTPS se marca Secure
)

STATE = {"db": None, "table": None, "schema_text": None, "model": None}
DEFAULT_LIMIT = 1000

# Se eliminó la lógica de autenticación (login, logout, require_login).

@app.route("/health")
def health():
    return {"ok": True}

# --------- App principal ----------
def apply_default_limit(sql: str, limit: int = DEFAULT_LIMIT) -> str:
    low = sql.lower()
    if " limit " in low:
        return sql
    return f"SELECT * FROM ({sql}) AS _sub LIMIT {limit}"

def get_api_key():
    return session.get("openai_api_key") or os.environ.get("OPENAI_API_KEY")

@app.route("/", methods=["GET", "POST"])
def index():
    api_key = get_api_key()
    
    # ARREGLO PARA JINJA2 (UndefinedError: 'os' is undefined)
    env_api_key_status = "OK" if os.environ.get('OPENAI_API_KEY') else "MISSING"

    # *** CORRECCIÓN FINAL DE REGEX ***
    # Acepta: sk- seguido de cualquier combinación de letras, números, guiones (-) y guiones bajos (_)
    OPENAI_KEY_REGEX = r'^sk-[a-zA-Z0-9_-]{32,}$' 

    if request.method == "POST":
        # 0) Recibir la clave API por formulario
        if "set_api_key" in request.form:
            new_key = request.form.get("openai_api_key", "").strip()
            
            # *** VALIDACIÓN CORREGIDA ***
            if new_key and re.match(OPENAI_KEY_REGEX, new_key):
                session["openai_api_key"] = new_key
                STATE.update({"model": None})
                flash("Clave API de OpenAI guardada. Sube un CSV para continuar.", "info")
            elif not new_key:
                session.pop("openai_api_key", None)
                STATE.update({"model": None})
                flash("Clave API de OpenAI eliminada de la sesión.", "info")
            else:
                 # Mensaje de error ajustado.
                 flash("Error: La clave API no parece tener el formato correcto (debe empezar con 'sk-' y ser alfanumérica, incluyendo '-' y '_').", "error")
            return redirect(url_for("index"))

        # 1) Cargar CSV
        elif "csv_file" in request.files:
            if not api_key:
                flash("Error: Primero ingresa la Clave API de OpenAI.", "error")
                return redirect(url_for("index"))
            
            f = request.files["csv_file"]
            if not f.filename or not f.filename.lower().endswith(".csv"):
                flash("Sube un archivo .csv", "error")
                return redirect(url_for("index"))

            try:
                df = pd.read_csv(f)
                table_name = (request.form.get("table_name") or "data").strip() or "data"

                db = CSVDb()
                db.load_dataframe(df, table_name)

                schema_text = db.describe_schema(table_name)
                system_prompt = build_system_prompt(schema_text, dialect="SQLite")

                nltosql = NLtoSQL(system_prompt=system_prompt, model="gpt-4o-mini", openai_api_key=api_key)

                STATE.update({"db": db, "table": table_name, "schema_text": schema_text, "model": nltosql})
                flash(f"CSV cargado en tabla '{table_name}' con {len(df)} filas. ¡Ahora pregunta!", "success")
            except Exception as e:
                flash(f"Error al cargar CSV o inicializar el modelo: {e}", "error")

            return redirect(url_for("index"))

        # 2) NL→SQL + ejecutar (solo lectura)
        elif "user_query" in request.form:
            if not (STATE["db"] and STATE["model"] and STATE["table"]):
                flash("Primero ingresa la Clave API y luego carga un CSV.", "error")
                return redirect(url_for("index"))

            user_query = request.form["user_query"].strip()
            if not user_query:
                flash("Escribe una pregunta.", "error")
                return redirect(url_for("index"))

            try:
                sql = STATE["model"].nl_to_sql(user_query).strip()
                ok, reason, clean = is_safe_select(sql)
                if not ok:
                    flash(f"Consulta bloqueada: {reason}", "error")
                    return redirect(url_for("index"))

                final_sql = apply_default_limit(clean)
                df = STATE["db"].query(final_sql)
                preview = df.head(DEFAULT_LIMIT)
                
                return render_template(
                    "index.html",
                    table_name=STATE["table"],
                    schema_text=STATE["schema_text"],
                    last_sql=final_sql,
                    result_html=preview.to_html(classes="table table-sm table-striped", index=False, border=0),
                    api_key_status="OK" if api_key else "MISSING",
                    session_api_key=session.get("openai_api_key", ""),
                    env_api_key_status=env_api_key_status 
                )
            except Exception as e:
                flash(f"Error en la consulta IA/SQL: {e}", "error")
                return redirect(url_for("index"))

    # GET inicial o después de redirección
    return render_template(
        "index.html",
        table_name=STATE["table"],
        schema_text=STATE["schema_text"],
        last_sql=None,
        result_html=None,
        api_key_status="OK" if api_key else "MISSING",
        session_api_key=session.get("openai_api_key", ""),
        env_api_key_status=env_api_key_status
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True, use_reloader=False)