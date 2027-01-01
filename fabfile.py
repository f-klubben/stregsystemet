from fabric import task


@task
def deploy(c):
    with c.cd("/data/stregsystem"):
        c.sudo("systemctl stop stregsystem.socket")
        c.sudo("systemctl stop stregsystem.service")
        c.sudo("git pull --ff-only", user="stregsystem")
        with c.prefix("source /data/stregsystem/venv/bin/activate"):
            c.sudo("pip install -rrequirements.txt", user="stregsystem")
            c.sudo("pip install -rrequirements-prod.txt", user="stregsystem")
            c.sudo("python manage.py collectstatic --noinput", user="stregsystem")
            c.sudo("python manage.py migrate", user="stregsystem")
            c.sudo("python manage.py reloadthemes database", user="stregsystem")
        c.sudo("systemctl start stregsystem.socket")
