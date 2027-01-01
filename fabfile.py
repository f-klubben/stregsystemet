from fabric import task


def run(c, cmd):
    return c.sudo(
        f"bash -c 'cd /data/stregsystem && source venv/bin/activate && {cmd}'",
        user="stregsystem",
    )


@task
def deploy(c):
    c.sudo("systemctl stop stregsystem.socket")
    c.sudo("systemctl stop stregsystem.service")
    before = run(c, "git stash list | wc -l").stdout.strip()
    run(c, "git stash")
    run(c, "git pull --ff-only")
    after = run(c, "git stash list | wc -l").stdout.strip()
    if int(after) > int(before):
        run(c, "git stash pop")
    run(c, "pip install -r requirements.txt")
    run(c, "pip install -r requirements-prod.txt")
    run(c, "python manage.py collectstatic --noinput")
    run(c, "python manage.py migrate")
    run(c, "python manage.py reloadthemes database")
    c.sudo("systemctl start stregsystem.socket")
