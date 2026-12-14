"""`deploy:` settings, the shipped Hetzner module and `deploy.render` (deploy-t01).

The module ships with the factory under factory/templates/deploy/hetzner/ and nothing here runs
Terraform: render only writes the working directory, so its files must hold no secret."""

import json
import re
import stat
from pathlib import Path

import pytest

from factory import config as C
from factory import deploy
from factory.agents import PROVIDER_KEYS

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
