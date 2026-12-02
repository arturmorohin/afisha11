#!/usr/bin/env python3
"""Общий smoke штатного приложения через Unix-сокет: liveness + готовность V019."""
import sys
import time

import httpx

with httpx.Client(base_url='http://localhost', transport=httpx.HTTPTransport(uds=sys.argv[1]), timeout=3) as client:
    for _ in range(60):
        try:
            health = client.get('/api/v1/health')
            ready = client.get('/api/v1/health/ready')
            if health.status_code == 200 and ready.status_code == 200:
                break
        except httpx.TransportError:
            pass
        time.sleep(.5)
    else:
        raise RuntimeError('health/readiness failed')
    assert health.json()['status'] == 'ok'
    result = ready.json()
    assert result['status'] == 'ready' and result['database'] == 'ok' and result['locale'] == 'ok' and result['schema_version'] == 'V019'
    print('LIVENESS=PASS READINESS=PASS DB=PASS LOCALE=PASS V019=PASS')
