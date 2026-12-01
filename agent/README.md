# wonway (agent)

Python agent for WonWay: the FX desk agent, the seller and buyer settlement agents, the chat
controller, the dashboard and the CLI. See the [repository README](../README.md) for the full
project.

```bash
pip install -e ".[chain,server]"     # web3 for on-chain mode, FastAPI/uvicorn for the dashboard
python -m wonway demo                # in-memory end-to-end demo
python -m wonway serve               # dashboard at http://127.0.0.1:8000 (simulation)
python -m wonway serve --mode chain  # same dashboard on the HSK Chain testnet deployment
python -m pytest                     # tests
```
