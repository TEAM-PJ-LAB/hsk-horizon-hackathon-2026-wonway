"""Live HSP pieces that need a real wallet: the EIP-712 signer and the operator prompts.

The private key stays in this process: `typed_data_signer` signs the EIP-712 data that HSP's
`prepare_payment` returns and hands back only the signature.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")


def normalize_typed_data(typed_data: dict[str, Any]) -> dict[str, Any]:
    """Coerce JSON-friendly values (numbers as strings, bytes as hex) to the types the EIP-712
    encoder expects, following the `types` map that comes with the data."""
    data = _unwrap(typed_data)
    types = data["types"]

    def norm(type_name: str, value: Any) -> Any:
        if type_name.endswith("[]"):
            return [norm(type_name[:-2], item) for item in value]
        if type_name in types:
            return {f["name"]: norm(f["type"], value[f["name"]]) for f in types[type_name] if f["name"] in value}
        if type_name.startswith(("uint", "int")) and isinstance(value, str):
            return int(value, 0)
        if type_name.startswith("bytes") and type_name != "bytes" and isinstance(value, str):
            return bytes.fromhex(value.removeprefix("0x"))
        return value

    out = dict(data)
    if "EIP712Domain" in types:
        out["domain"] = norm("EIP712Domain", data["domain"])
    elif isinstance(data["domain"].get("chainId"), str):
        out["domain"] = {**data["domain"], "chainId": int(data["domain"]["chainId"], 0)}
    out["message"] = norm(data["primaryType"], data["message"])
    return out


def _unwrap(typed_data: Any) -> dict[str, Any]:
    if isinstance(typed_data, str):
        typed_data = json.loads(typed_data)
    required = {"types", "primaryType", "domain", "message"}
    if isinstance(typed_data, dict):
        if required <= typed_data.keys():
            return typed_data
        for value in typed_data.values():
            if isinstance(value, (dict, str)):
                try:
                    return _unwrap(value)
                except ValueError:
                    continue
    raise ValueError("EIP-712 data needs types, primaryType, domain and message")


def typed_data_signer(private_key: str) -> tuple[str, Callable[[dict[str, Any]], str]]:
    """Return (payer address, sign function). The key never leaves this process."""
    from eth_account import Account

    account = Account.from_key(private_key)

    def sign(typed_data: dict[str, Any]) -> str:
        signed = account.sign_typed_data(full_message=normalize_typed_data(typed_data))
        signature = signed.signature.hex()
        return signature if signature.startswith("0x") else "0x" + signature

    return account.address, sign


def ask(prompt: str, read: Callable[[str], str] = input) -> str:
    return read(prompt).strip()


def ask_address(prompt: str, read: Callable[[str], str] = input, not_equal: str | None = None) -> str:
    while True:
        value = ask(prompt, read)
        if not ADDRESS.match(value):
            print("  enter a 0x address with 40 hex characters")
            continue
        if not_equal and value.lower() == not_equal.lower():
            print("  the recipient must not be the payer wallet")
            continue
        return value


def confirm_payment(summary: dict[str, Any], decimals: int = 6, read: Callable[[str], str] = input) -> bool:
    """Show what is about to be signed and require an explicit yes."""
    raw = int(summary["token_total_raw"])
    print("\nHSP payment to sign")
    print(f"  merchant     {summary.get('merchant_name')}")
    print(f"  recipient    {summary.get('pay_to')}")
    print(f"  payer        {summary.get('payer')}")
    print(f"  network      {summary.get('network')} (chain {summary.get('chain_id')})")
    print(f"  token        {summary.get('coin')} {summary.get('token')}")
    print(f"  amount       {raw} raw = {raw / 10**decimals:,.6f} {summary.get('coin')}")
    print(f"  quote valid  until {summary.get('quote_expires_at')}")
    return ask("Sign and submit this payment? Type yes: ", read).lower() == "yes"
