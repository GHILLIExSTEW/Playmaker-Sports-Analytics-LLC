# Research desk service

`research_desk.py` answers the research threads. It runs on CT 116 as `research-desk.service` from
`/opt/research-desk/research_desk.py` (port 8089, reachable only from the bot container).

Edit it here, test with `python -m pytest tests/test_research_desk.py`, push, then deploy from the Proxmox host
(after the bot container has pulled `main`):

```sh
pct pull 101 /opt/discord-bot/research_desk/research_desk.py /tmp/research_desk.py
pct push 116 /tmp/research_desk.py /opt/research-desk/research_desk.py --perms 0644
pct exec 116 -- systemctl restart research-desk
pct exec 116 -- systemctl is-active research-desk
```

A bot restart does not update this service.
