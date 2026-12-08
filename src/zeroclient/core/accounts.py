import configparser
import os

from .config import (
    ACCOUNTS_FILE,
    DEFAULT_ACCOUNTS_FILE,
    resolve_user_file,
)


def _accounts_path():
    return resolve_user_file(
        "launcher_accounts.ini",
        ACCOUNTS_FILE,
        DEFAULT_ACCOUNTS_FILE,
    )


def load_account_list():
    accounts_path = _accounts_path()
    if not os.path.exists(accounts_path):
        return []
    config = configparser.ConfigParser()
    config.read(accounts_path, encoding="utf-8")
    if not config.has_section("Accounts"):
        return []

    accounts = []
    for value in config["Accounts"].values():
        name = (value or "").strip()
        if name and name not in accounts:
            accounts.append(name)
    return accounts


def save_account_list(accounts):
    config = configparser.ConfigParser()
    config["Accounts"] = {}
    for index, name in enumerate((accounts or [])[:12], start=1):
        clean_name = (name or "").strip()
        if clean_name:
            config["Accounts"][f"account_{index}"] = clean_name

    accounts_path = _accounts_path()
    os.makedirs(os.path.dirname(os.path.abspath(accounts_path)), exist_ok=True)
    with open(accounts_path, "w", encoding="utf-8") as configfile:
        config.write(configfile)
