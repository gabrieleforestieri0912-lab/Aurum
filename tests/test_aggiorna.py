"""Aggiornamento da GitHub: con repository git veri in una cartella temporanea (origin = GitHub)."""
import subprocess

import pytest

import aggiorna


def run(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def commit(repo, files, message):
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    run(repo, "add", *files)
    run(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """dev pubblica su origin, friend ha scaricato Aurum con git clone."""
    empty = tmp_path / "gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))  # niente impostazioni git del computer nei test
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{k}_NAME", "test")
        monkeypatch.setenv(f"{k}_EMAIL", "test@example.com")
    origin, dev, friend = tmp_path / "origin.git", tmp_path / "dev", tmp_path / "friend"
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    run(tmp_path, "clone", "-q", str(origin), str(dev))
    run(dev, "checkout", "-q", "-b", "main")
    commit(dev, {"config.yaml": "a: 1\n", "requirements.txt": "pyyaml\n"}, "prima versione")
    run(dev, "push", "-q", "origin", "main")
    run(tmp_path, "clone", "-q", str(origin), str(friend))
    installed = []
    monkeypatch.setattr(aggiorna, "install_requirements", lambda cwd: installed.append(cwd) or True)
    return dev, friend, installed


def publish(dev, files, message="nuova versione"):
    commit(dev, files, message)
    run(dev, "push", "-q", "origin", "main")


def test_new_version_arrives_and_new_libraries_are_installed(repos):
    dev, friend, installed = repos
    publish(dev, {"config.yaml": "a: 2\n", "requirements.txt": "pyyaml\nrequests\n"})
    changed, msg = aggiorna.update(friend)
    assert changed and msg.startswith("Aggiornato alla versione")
    assert (friend / "config.yaml").read_text() == "a: 2\n" and installed == [friend]


def test_libraries_are_reinstalled_only_when_requirements_change(repos):
    dev, friend, installed = repos
    publish(dev, {"config.yaml": "a: 2\n"})
    assert aggiorna.update(friend)[0] and installed == []


def test_nothing_new(repos):
    _, friend, _ = repos
    changed, msg = aggiorna.update(friend)
    assert not changed and "gia' aggiornata" in msg


def test_personal_settings_do_not_block_the_update(repos):
    dev, friend, _ = repos
    (friend / "config.local.yaml").write_text("a: 5\n")  # file personale, sconosciuto a git
    publish(dev, {"config.yaml": "a: 2\n"})
    assert aggiorna.update(friend)[0]
    assert (friend / "config.local.yaml").read_text() == "a: 5\n"


def test_local_changes_to_aurum_files_are_kept_and_explained(repos):
    dev, friend, _ = repos
    (friend / "config.yaml").write_text("a: 9\n")
    publish(dev, {"config.yaml": "a: 2\n"})
    changed, msg = aggiorna.update(friend)
    assert not changed and "config.yaml" in msg and "config.local.yaml" in msg
    assert (friend / "config.yaml").read_text() == "a: 9\n"


def test_local_commits_are_not_overwritten(repos):
    dev, friend, _ = repos
    commit(friend, {"mio.txt": "x"}, "commit dell'amico")
    publish(dev, {"config.yaml": "a: 2\n"})
    changed, msg = aggiorna.update(friend)
    assert not changed and "commit locali" in msg


def test_only_main_is_followed(repos):
    dev, friend, _ = repos
    run(friend, "checkout", "-q", "-b", "prova")
    publish(dev, {"config.yaml": "a: 2\n"})
    changed, msg = aggiorna.update(friend)
    assert not changed and "prova" in msg


def test_github_unreachable(repos, tmp_path):
    _, friend, _ = repos
    run(friend, "remote", "set-url", "origin", str(tmp_path / "non-esiste.git"))
    changed, msg = aggiorna.update(friend)
    assert not changed and "non raggiungibile" in msg


def test_folder_not_downloaded_with_git(tmp_path):
    changed, msg = aggiorna.update(tmp_path)
    assert not changed and "non scaricata con git" in msg


def test_version_names_the_commit(repos):
    _, friend, _ = repos
    short = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=friend, capture_output=True,
                           text=True).stdout.strip()
    assert aggiorna.version(friend).startswith(short + " del ")
