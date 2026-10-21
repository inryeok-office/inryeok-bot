from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_compose_declares_gsmsv_egress_mtu_and_limits_postgres_to_default_network() -> None:
    compose = (ROOT / "compose.yml").read_text(encoding="utf-8")

    assert "github_egress:" in compose
    assert 'com.docker.network.driver.mtu: "1400"' in compose
    assert "gw_priority: 1" in compose
    postgres_section = compose.split("  postgres:\n", 1)[1].split("  caddy:\n", 1)[0]
    assert "github_egress" not in postgres_section


def test_secret_preflight_enforces_private_key_owner_group_and_mode() -> None:
    preflight = (ROOT / "deploy" / "prepare_github_app_secret.sh").read_text(encoding="utf-8")

    assert 'service_group="${GITHUB_APP_SECRET_GROUP:-inryeok-worker}"' in preflight
    assert 'expected_gid="${GITHUB_APP_SECRET_GID:-10001}"' in preflight
    assert 'chown root:"${service_group}"' in preflight
    assert "chmod 0640" in preflight
    assert '"${mode}" != "640"' in preflight
