"""`deploy:` settings, the shipped Hetzner module, `deploy.render` and `factory deploy`.

The module ships with the factory under factory/templates/deploy/hetzner/. Nothing here runs a
real Terraform: render only writes the working directory, and the engine `factory deploy` runs is
a fake executable on PATH that records its calls and prints a canned `output -json`, so no test
reaches the network and no rendered file or command line holds a secret."""

import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

import pytest
import yaml

from conftest import git
from factory import config as C
from factory import deploy
from factory.agents import PROVIDER_KEYS
from factory.cli import main

MODULE = Path(__file__).resolve().parents[1] / "factory" / "templates" / "deploy" / "hetzner"
MODULE_FILES = ("main.tf", "variables.tf", "outputs.tf", "cloud-init.yaml")


def test_deploy_settings_have_defaults_and_reject_unknown_keys():
    assert C.parse({}).deploy is None                     # nothing under `deploy:` in the config

    d = C.parse({"deploy": {"provider": "hetzner"}}).deploy
    assert d.provider == "hetzner"
    assert d.name == "factory-devbox" and d.server_type == "cx33"
    assert d.location == "fsn1" and d.image == "ubuntu-24.04"
    assert d.ssh_key == "~/.ssh/id_ed25519.pub"
    assert list(d.ssh_from) == ["0.0.0.0/0", "::/0"]
    assert d.engine is None                              # unset: the first engine found on PATH

    d = C.parse({"deploy": {"provider": "hetzner", "name": "box-01", "server_type": "cx22",
                            "location": "nbg1", "image": "debian-12", "ssh_key": "~/.ssh/k.pub",
                            "ssh_from": ["10.0.0.0/8"], "engine": "tofu"}}).deploy
    assert (d.name, d.server_type, d.location, d.image, d.ssh_key) == \
        ("box-01", "cx22", "nbg1", "debian-12", "~/.ssh/k.pub")
    assert list(d.ssh_from) == ["10.0.0.0/8"] and d.engine == "tofu"
    assert C.parse({"deploy": {"provider": "hetzner", "engine": "terraform"}}).deploy.engine == \
        "terraform"
    assert C.parse({"deploy": {"provider": "hetzner", "name": "a" * 63}}).deploy.name == "a" * 63

    # every refusal names the offending key
    with pytest.raises(C.ConfigError, match="colour"):
        C.parse({"deploy": {"provider": "hetzner", "colour": "red"}})
    with pytest.raises(C.ConfigError, match="provider"):
        C.parse({"deploy": {"provider": "aws"}})
    with pytest.raises(C.ConfigError, match="engine"):
        C.parse({"deploy": {"provider": "hetzner", "engine": "pulumi"}})
    for bad in ("Demo", "under_score", "box name", "a" * 64):
        with pytest.raises(C.ConfigError, match="name"):
            C.parse({"deploy": {"provider": "hetzner", "name": bad}})


def test_the_module_declares_the_key_firewall_and_labelled_server():
    for filename in MODULE_FILES:
        assert (MODULE / filename).is_file(), f"the module is missing {filename}"
    main = (MODULE / "main.tf").read_text()
    variables = (MODULE / "variables.tf").read_text()
    outputs = (MODULE / "outputs.tf").read_text()

    # the hcloud provider at a pinned major version
    assert re.search(r'source\s*=\s*"hetznercloud/hcloud"', main)
    assert re.search(r'version\s*=\s*"~>\s*\d', main)

    # one deploy key, from var.ssh_public_key
    assert re.search(r'"hcloud_ssh_key"\s+"[\w.-]+"', main)
    assert re.search(r'public_key\s*=\s*var\.ssh_public_key', main)

    # a firewall that allows inbound TCP 22 from var.ssh_from, and nothing else
    assert re.search(r'"hcloud_firewall"\s+"[\w.-]+"', main)
    ports = re.findall(r'port\s*=\s*"([^"]*)"', main)
    assert ports and set(ports) == {"22"}
    directions = re.findall(r'direction\s*=\s*"([^"]*)"', main)
    assert directions and set(directions) == {"in"}
    assert re.search(r'protocol\s*=\s*"tcp"', main)
    assert re.search(r'source_ips\s*=\s*var\.ssh_from', main)

    # a server with that key, that firewall, the label factory = var.name and the cloud-init
    assert re.search(r'"hcloud_server"\s+"[\w.-]+"', main)
    assert re.search(r'ssh_keys\s*=\s*\[\s*hcloud_ssh_key\.', main)
    assert re.search(r'firewall_ids\s*=\s*\[\s*hcloud_firewall\.', main)
    assert re.search(r'labels\s*=\s*\{[^}]*factory\s*=\s*var\.name', main, re.S)
    assert re.search(r'server_type\s*=\s*var\.server_type', main)
    assert re.search(r'image\s*=\s*var\.image', main)
    assert re.search(r'location\s*=\s*var\.location', main)
    assert re.search(r'name\s*=\s*var\.name', main)
    assert re.search(r'user_data\s*=\s*\w+\([^)]*cloud-init\.yaml', main)

    # the variables the settings fill, and the two addresses as outputs
    for v in ("name", "server_type", "location", "image", "ssh_public_key", "ssh_from"):
        assert re.search(rf'variable\s+"{v}"', variables), v
    assert re.search(r'output\s+"ipv4"', outputs) and re.search(r'output\s+"ipv6"', outputs)
    assert "ipv4_address" in outputs and "ipv6_address" in outputs

    # nothing reads the token or declares a variable for it: the provider reads its environment
    for filename in MODULE_FILES:
        text = (MODULE / filename).read_text()
        assert "HCLOUD_TOKEN" not in text
        assert not re.search(r'variable\s+"[^"]*token', text, re.I)


def test_cloud_init_sets_up_the_factory_user_without_secrets():
    text = (MODULE / "cloud-init.yaml").read_text()
    low = text.lower()

    # a `factory` user without sudo, whose authorized key is the deploy key
    assert re.search(r'(?:user|name)\s*:\s*factory\b', text)
    bare = "\n".join(re.sub(r'#.*', '', line) for line in text.splitlines())   # drop comments
    assert not re.search(r'\bsudo\b', re.sub(r'sudo\s*:\s*(?:false|no|none)\b', '', bare))
    assert "authorized_keys" in text
    assert re.search(r'ssh_public_key|ssh_key|public_key', text)

    # SSH password logins are disabled
    assert re.search(r'ssh_pwauth\s*:\s*false', text) or "PasswordAuthentication no" in text

    # git, curl, ca-certificates and bubblewrap as packages
    inline = re.search(r'^packages:\s*(\[.*\])\s*$', text, re.M)
    block = re.search(r'^packages:\s*\n((?:[ \t]*-[^\n]*\n?)+)', text, re.M)
    listed = (inline.group(1) if inline else block.group(1) if block else text)
    for package in ("git", "curl", "ca-certificates", "bubblewrap"):
        assert re.search(rf'\b{package}\b', listed), package

    # gh from GitHub's own apt repository, and uv for the factory user in ~/.local/bin
    assert re.search(r'cli\.github\.com', text)
    assert re.search(r'\bgh\b', listed) or re.search(r'apt(?:-get)?\s+install[^\n]*\bgh\b', text)
    assert re.search(r'\buv\b', text) and ".local/bin" in text

    # bwrap may run: an AppArmor profile where unprivileged user namespaces are restricted
    assert "apparmor" in low
    assert re.search(r'userns|user[\s_-]?namespaces', low)
    assert re.search(r'\bbwrap\b', text) or "bubblewrap" in listed

    # the bootstrap waits for this
    assert "/var/lib/factory/cloud-init-done" in text

    # no token, key or password
    for secret in ("HCLOUD_TOKEN", "FACTORY_DEPLOY_GH_TOKEN", *PROVIDER_KEYS.values()):
        assert secret not in text
    assert "PRIVATE KEY" not in text
    assert not re.search(r'(?im)^\s*password\s*[:=]\s*\S+', text)


def test_render_writes_the_module_and_variables_without_secrets(tmp_path, monkeypatch):
    key = tmp_path / "id_ed25519.pub"
    key.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1tXk test@host\n")
    cfg = C.parse({"deploy": {"provider": "hetzner", "name": "demo-box", "server_type": "cx22",
                              "location": "nbg1", "image": "debian-12", "ssh_key": str(key),
                              "ssh_from": ["10.0.0.0/8"], "engine": "tofu"}})
    home = tmp_path / "factory-home"
    box = home / "deploy" / "demo-box"
    (box / ".terraform").mkdir(parents=True)             # a previous run's engine state
    (box / ".terraform" / "marker").write_text("plugins")
    (box / "terraform.tfstate").write_text('{"serial": 7}')
    (box / "terraform.tfstate.backup").write_text('{"serial": 6}')

    secrets = {"HCLOUD_TOKEN": "hcloud-secret-token", "FACTORY_DEPLOY_GH_TOKEN": "gh-secret-token",
               **{k: f"{k.lower()}-secret-value" for k in PROVIDER_KEYS.values()}}
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)

    out = deploy.render(cfg, home)
    assert out == box

    # the module, copied verbatim, next to the state that was already there
    for filename in MODULE_FILES:
        assert (box / filename).read_text() == (MODULE / filename).read_text()
    assert (box / ".terraform" / "marker").read_text() == "plugins"
    assert json.loads((box / "terraform.tfstate").read_text())["serial"] == 7
    assert json.loads((box / "terraform.tfstate.backup").read_text())["serial"] == 6

    tfvars = json.loads((box / "terraform.tfvars.json").read_text())
    assert tfvars == {"name": "demo-box", "server_type": "cx22", "location": "nbg1",
                      "image": "debian-12", "ssh_from": ["10.0.0.0/8"],
                      "ssh_public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1tXk test@host\n"}

    # the directory and the files it wrote are readable only by their owner
    assert stat.S_IMODE(box.stat().st_mode) & 0o077 == 0
    for filename in (*MODULE_FILES, "terraform.tfvars.json"):
        assert stat.S_IMODE((box / filename).stat().st_mode) & 0o077 == 0, filename

    # no rendered file holds the value of a token or provider key set in the environment
    for path in sorted(box.rglob("*")):
        if path.is_file():
            body = path.read_bytes()
            for value in secrets.values():
                assert value.encode() not in body, path

    # a missing key file says how to fix it
    absent = tmp_path / "absent.pub"
    cfg = C.parse({"deploy": {"provider": "hetzner", "name": "demo-box", "ssh_key": str(absent)}})
    with pytest.raises(deploy.DeployError,
                      match=rf"ssh key [^\n]*{absent.name} not found: "
                            r"set deploy\.ssh_key or create the key"):
        deploy.render(cfg, home)


# ------------------------------------------------------------- provisioning (deploy-t02)
#
# The engine is a fake executable on PATH: it records how it was called and prints a canned
# `output -json`, so these tests see the real command lines, working directories and environments
# without the network, a Hetzner project or a real Terraform. Its output is the operator's
# terminal output, so these tests read the process's file descriptors (capfd), not Python's stdout.

IPV4 = "203.0.113.10"                    # TEST-NET-3: the address the fake engine reports
IPV6 = "2001:db8:4c2d::10"
TOKEN = "hcloud-token-5f2a91c8e7b34d06"  # distinctive: nothing the deploy writes may hold it
KEY_FILE = "deploy-key.pub"              # the public key the settings point at

FAKE_ENGINE = '''\
#!__PYTHON__
# Test double for terraform and tofu. Every copy lives in one directory, so which name it was
# invoked as, its arguments, its working directory and its environment land in one state file.
import json, os, sys

here = os.path.dirname(os.path.abspath(__file__))
state = os.path.join(here, "engine-state.json")
calls = json.load(open(state)) if os.path.exists(state) else []
calls.append({"engine": os.path.basename(sys.argv[0]), "args": sys.argv[1:],
              "cwd": os.getcwd(), "env": dict(os.environ)})
with open(state, "w") as f:
    json.dump(calls, f)

step = sys.argv[1] if len(sys.argv) > 1 else ""
config = os.path.join(here, "engine-config.json")
settings = json.load(open(config)) if os.path.exists(config) else {}
fail = (settings.get("fail") or {}).get(step)
if fail is not None:
    print("fake " + os.path.basename(sys.argv[0]) + " " + step + ": boom", file=sys.stderr)
    sys.exit(int(fail))
if step == "output":                     # `terraform output -json` prints the addresses, nothing else
    print(json.dumps({"ipv4": {"value": "__IPV4__"}, "ipv6": {"value": "__IPV6__"}}))
else:
    print("fake " + os.path.basename(sys.argv[0]) + " " + step + ": streamed output")
sys.exit(0)
'''


def write_engine(bin: Path, names: tuple[str, ...] = ("terraform", "tofu")) -> Path:
    """Install the fake engine under each name, every copy sharing one recorded-calls state file."""
    bin.mkdir(parents=True, exist_ok=True)
    script = (FAKE_ENGINE.replace("__PYTHON__", sys.executable)
              .replace("__IPV4__", IPV4).replace("__IPV6__", IPV6))
    for name in names:
        (bin / name).write_text(script)
        (bin / name).chmod(0o755)
    return bin / "engine-state.json"


def engine_calls(state: Path) -> list[dict]:
    """What the fake engine was asked to run, in order."""
    return json.loads(state.read_text()) if state.exists() else []


def engine_fails_on(state: Path, steps: dict[str, int]) -> None:
    """Make the fake engine exit with the given code on each named step."""
    (state.parent / "engine-config.json").write_text(json.dumps({"fail": steps}))


def bin_with_only(tmp_path: Path, monkeypatch, name: str, names: tuple[str, ...]) -> Path:
    """PATH holding only the fake engine names given, plus git: no engine unless one is named."""
    state = write_engine(tmp_path / name, names)
    real_git = shutil.which("git")
    assert real_git, "git must be on PATH for the deploy's config lookup"
    (state.parent / "git").symlink_to(real_git)
    monkeypatch.setenv("PATH", str(state.parent))
    return state


@pytest.fixture
def fake_engine(tmp_path: Path, monkeypatch) -> Path:
    """The fake engine on PATH as terraform and tofu, ahead of any real one; its state file."""
    state = write_engine(tmp_path / "engine-bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'engine-bin'}{os.pathsep}{os.environ['PATH']}")
    return state


def write_config(repo: Path, engine: str | None = "tofu", deploy: bool = True) -> None:
    """(Re)write the repository's .factory/config.yaml: one Hetzner box, or nothing about a box."""
    settings = {"provider": "hetzner", "name": "demo-box", "ssh_key": str(repo / KEY_FILE)}
    if engine:
        settings["engine"] = engine
    body = {"deploy": settings} if deploy else {"name": "demo"}
    (repo / C.CONFIG_PATH).write_text(yaml.safe_dump(body, sort_keys=False))


def make_deploy_repo(root: Path) -> Path:
    """A git repository whose .factory/config.yaml deploys one box (demo-box, engine tofu)."""
    repo = root / "deploy-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / KEY_FILE).write_text("ssh-ed25519 AAAAC3NzaC1lZDI1tXk test@host\n")
    write_config(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "deploy settings")
    return repo


@pytest.fixture
def deploy_repo(tmp_path: Path, monkeypatch, home) -> Path:
    """The deploying machine: a checkout (now cwd) that deploys a box, $FACTORY_HOME set aside."""
    repo = make_deploy_repo(tmp_path)
    monkeypatch.chdir(repo)
    return repo


def _said(capfd, message: str):
    """The message reached the operator, on stdout or stderr; returns what was captured."""
    out = capfd.readouterr()
    assert message in out.out + out.err, (message, out)
    return out


def test_deploy_refuses_without_settings_engine_or_token(tmp_path, monkeypatch, deploy_repo, capfd):
    """`factory deploy` exits 1 before running anything when the settings, the engine or the token
    are missing: the engine records no call."""
    state = write_engine(tmp_path / "engine-bin")
    with_engines = f"{state.parent}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setenv("PATH", with_engines)
    monkeypatch.setenv("HCLOUD_TOKEN", TOKEN)

    # a config with no `deploy:` section: there is no box to provision
    write_config(deploy_repo, deploy=False)
    assert main(["deploy"]) == 1
    _said(capfd, "no deploy: section in .factory/config.yaml")
    assert engine_calls(state) == []

    # the engine the settings name isn't on PATH, though the other one is
    write_config(deploy_repo, engine="terraform")
    lonely = bin_with_only(tmp_path, monkeypatch, "only-tofu", ("tofu",))
    assert main(["deploy"]) == 1
    _said(capfd, "deploy needs terraform or tofu on PATH")
    assert engine_calls(lonely) == []
    monkeypatch.setenv("PATH", with_engines)

    # no engine configured, and neither terraform nor tofu on PATH
    write_config(deploy_repo, engine=None)
    empty = bin_with_only(tmp_path, monkeypatch, "no-engine", ())
    assert main(["deploy"]) == 1
    _said(capfd, "deploy needs terraform or tofu on PATH")
    assert engine_calls(empty) == []
    monkeypatch.setenv("PATH", with_engines)
    write_config(deploy_repo)

    # HCLOUD_TOKEN unset
    monkeypatch.delenv("HCLOUD_TOKEN", raising=False)
    assert main(["deploy"]) == 1
    _said(capfd, "set HCLOUD_TOKEN to a Hetzner Cloud API token first")
    assert engine_calls(state) == []


def test_deploy_runs_init_and_apply_and_prints_the_address(deploy_repo, home, monkeypatch,
                                                           fake_engine, capfd):
    """The full run: init then apply on the rendered directory, then `output -json` for it."""
    monkeypatch.setenv("HCLOUD_TOKEN", TOKEN)
    capfd.readouterr()
    assert main(["deploy"]) == 0
    box = home / "deploy" / "demo-box"

    calls = engine_calls(fake_engine)
    assert [c["args"] for c in calls] == [["init", "-input=false"],
                                          ["apply", "-input=false", "-auto-approve"],
                                          ["output", "-json"]]
    # every step runs on the rendered directory
    assert all(Path(c["cwd"]) == box for c in calls)
    for call in calls[:2]:                    # init and apply: where the provider reads the token
        assert call["engine"] == "tofu"       # the engine the settings name
        assert call["env"]["TF_IN_AUTOMATION"] == "1"
        assert call["env"]["HCLOUD_TOKEN"] == TOKEN
    assert calls[2]["engine"] == "tofu"

    # it rendered before the engine ran: the module and the variables are in the engine's directory
    assert (box / "main.tf").is_file() and (box / "terraform.tfvars.json").is_file()
    out = capfd.readouterr()
    assert "fake tofu init: streamed output" in out.out       # the engine's output is streamed
    assert "fake tofu apply: streamed output" in out.out
    assert f"demo-box is up: ssh factory@{IPV4}" in out.out

    # no engine configured: the first of terraform and tofu on PATH
    fake_engine.unlink()
    write_config(deploy_repo, engine=None)
    assert main(["deploy"]) == 0
    assert {c["engine"] for c in engine_calls(fake_engine)} == {"terraform"}

    # a failing engine command stops the deploy with the engine, the step and its exit status
    write_config(deploy_repo)
    for step in ("init", "apply"):
        fake_engine.unlink()
        engine_fails_on(fake_engine, {step: 3})
        capfd.readouterr()
        assert main(["deploy"]) == 1
        out = _said(capfd, f"tofu {step} failed (exit 3)")
        assert "is up" not in out.out                        # nothing is reported up
        ran = [c["args"][0] for c in engine_calls(fake_engine)]
        assert ran[-1] == step and "output" not in ran       # nothing ran after the failure


def test_dry_run_only_plans(deploy_repo, home, monkeypatch, fake_engine, capfd):
    """`factory deploy --dry-run` shows the plan and changes nothing else: no apply, no address."""
    monkeypatch.setenv("HCLOUD_TOKEN", TOKEN)
    capfd.readouterr()
    assert main(["deploy", "--dry-run"]) == 0

    calls = engine_calls(fake_engine)
    assert [c["args"] for c in calls] == [["init", "-input=false"], ["plan", "-input=false"]]
    assert all(Path(c["cwd"]) == home / "deploy" / "demo-box" for c in calls)
    out = capfd.readouterr()
    assert "fake tofu plan: streamed output" in out.out   # the plan is what the operator sees
    assert "is up" not in out.out                         # nothing was provisioned, no address

    # the working directory holds what render wrote, and nothing the dry run added
    assert sorted(p.name for p in (home / "deploy" / "demo-box").iterdir()) == \
        sorted((*MODULE_FILES, "terraform.tfvars.json"))


def test_destroy_needs_yes(deploy_repo, home, monkeypatch, fake_engine, capfd):
    """`--destroy` without `--yes` threatens and stops; with `--yes` it destroys the box."""
    monkeypatch.setenv("HCLOUD_TOKEN", TOKEN)

    capfd.readouterr()
    assert main(["deploy", "--destroy"]) == 1
    _said(capfd, "this deletes demo-box and everything on it, including its board; "
                 "run again with --yes")
    assert engine_calls(fake_engine) == []                    # not even init ran

    assert main(["deploy", "--destroy", "--yes"]) == 0
    calls = engine_calls(fake_engine)
    assert calls[-1]["args"] == ["destroy", "-input=false", "-auto-approve"]
    assert {c["args"][0] for c in calls} <= {"init", "destroy"}
    assert all(Path(c["cwd"]) == home / "deploy" / "demo-box" for c in calls)
    assert "demo-box is gone" in capfd.readouterr().out


def test_the_token_never_reaches_a_command_line_or_file(deploy_repo, home, monkeypatch,
                                                        fake_engine, capfd):
    """HCLOUD_TOKEN reaches the engine through its environment only: never an argument, never a byte
    the deploy writes."""
    monkeypatch.setenv("HCLOUD_TOKEN", TOKEN)
    for argv in (["deploy"], ["deploy", "--dry-run"], ["deploy", "--destroy", "--yes"]):
        assert main(argv) == 0

    calls = engine_calls(fake_engine)
    # the runs really happened
    assert {c["args"][0] for c in calls} >= {"init", "apply", "output"}
    for call in calls:                          # no command line holds it
        assert TOKEN not in " ".join(call["args"]), call["args"]
    for call in (c for c in calls if c["args"][0] in ("init", "apply")):
        assert call["env"]["HCLOUD_TOKEN"] == TOKEN   # init and apply inherit it, that is all

    # nothing the deploy wrote under $FACTORY_HOME holds it either
    written = [p for p in sorted(home.rglob("*")) if p.is_file()]
    assert written, "the deploy must have rendered its working directory"
    for path in written:
        assert TOKEN.encode() not in path.read_bytes(), path
    assert TOKEN not in capfd.readouterr().out
