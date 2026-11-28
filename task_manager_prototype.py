import sqlite3, json, datetime

STATE_DIR = ".jarvis"

# Utility functions

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def db():
    conn = sqlite3.connect(f"{STATE_DIR}/chat.db", timeout=15)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            started_at TEXT,
            completed_at TEXT,
            status TEXT,
            type TEXT,
            detail TEXT,
            error TEXT
        )
    """)
    return conn

def register_task(task_type, detail):
    created = now()
    with db() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO tasks(created_at,status,type,detail) VALUES (?,?,?,?)",
                  (created, "pending", task_type, detail))
        task_id = cur.lastrowid
        conn.commit()
    return task_id

def update_task(task_id, status, error=None, completed=False):
    now_val = now()
    with db() as conn:
        cur = conn.cursor()
        if completed:
            cur.execute("UPDATE tasks SET status=?, error=?, completed_at=? WHERE id=?",
                      (status, error, now_val, task_id))
        else:
            cur.execute("UPDATE tasks SET status=?, error=?, started_at=? WHERE id=?",
                      (status, error, now_val, task_id))
        conn.commit()

def execute_task(task_id, task_type, detail):
    update_task(task_id, "running")
    try:
        if task_type == "shell":
            import subprocess
            r = subprocess.run(detail, shell=True, capture_output=True, text=True, timeout=60)
            output = r.stdout + r.stderr
            if r.returncode != 0:
                raise RuntimeError(f"Shell command failed with code {r.returncode}: {output[:1000]}")
            update_task(task_id, "completed", completed=True)
            return output
        elif task_type == "python":
            # Sandbox or limit execution - not enabled for safety
            raise NotImplementedError("Python code execution is disabled for security reasons.")
        elif task_type == "tool_call":
            # placeholder: detail is JSON string with keys: name, args
            args = json.loads(detail).get("args", {})
            # Here we would call the existing safe_execute(name, args) but isolated here
            update_task(task_id, "completed", completed=True)
            return f"Executed tool call {json.loads(detail).get('name', '')} with args {args}"
        else:
            update_task(task_id, "failed", error="Unknown task type", completed=True)
            return "Unknown task type"
    except Exception as e:
        update_task(task_id, "failed", error=str(e), completed=True)
        return str(e)

# Automated tests to check registration, updates, execution success and failure
if __name__ == "__main__":
    import os
    if not os.path.exists(STATE_DIR):
        os.makedirs(STATE_DIR)

    print("Starting Task Manager tests...")
    tid = register_task("shell", "echo hello")
    print(f"Registered task ID: {tid}")

    output = execute_task(tid, "shell", "echo hello")
    print(f"Execution output: {output.strip()}")

    assert output.strip() == "hello", "Shell execution failed"

    # Test fail case
    tid_fail = register_task("shell", "exit 1")
    output_fail = execute_task(tid_fail, "shell", "exit 1")
    print(f"Failed execution output (should mention failure): {output_fail}")
    assert "failed" in output_fail.lower() or "code 1" in output_fail.lower(), "Failure not captured"

    print("All tests passed!")
