from fabric import task


@task
def deploy(c):
    with c.cd("/data/stregsystem"):
        c.sudo("systemctl stop stregsystem.socket")
        c.sudo("systemctl stop stregsystem.service")
        before = c.sudo("git stash list | wc -l", user="stregsystem").stdout.strip()
        c.sudo("git stash", user="stregsystem")
        c.sudo("git pull --ff-only", user="stregsystem")
        after = c.sudo("git stash list | wc -l", user="stregsystem").stdout.strip()
        if int(after) > int(before):
            c.sudo("git stash pop", user="stregsystem")
        with c.prefix("source /data/stregsystem/venv/bin/activate"):
            c.sudo("pip install -rrequirements.txt", user="stregsystem")
            c.sudo("pip install -rrequirements-prod.txt", user="stregsystem")
            c.sudo("python manage.py collectstatic --noinput", user="stregsystem")
            c.sudo("python manage.py migrate", user="stregsystem")
            c.sudo("python manage.py reloadthemes database", user="stregsystem")
        c.sudo("systemctl start stregsystem.socket")
