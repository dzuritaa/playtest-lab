"""Synthetic dump/restore verification; only explicit local E6 CI databases."""
import argparse
from datetime import timedelta
from io import StringIO
import json
import os
from pathlib import Path
from unittest.mock import patch
import uuid

import django

django.setup()
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from apps.playtests.ingestion import receive_batch, six_months_after
from apps.playtests.models import PlaytestBudget, PlaytestDecision, PlaytestEvent, PlaytestRound, PlaytestRun, PlaytestTester
from apps.playtests.tests import LabFixture


def guard():
    config = connection.settings_dict
    if os.environ.get('PLAYTESTS_LOCAL_PROBE') != '1' or settings.SETTINGS_MODULE != 'config.settings.ci' or config['HOST'] != '127.0.0.1' or config['NAME'] not in ('e6_backup_source', 'e6_restored'):
        raise SystemExit('Refusing writes outside isolated E6 backup databases.')


def seed(path):
    if PlaytestRun.objects.exists(): raise SystemExit('Fixture database is not empty.')
    LabFixture.setUpTestData()
    past = timezone.now() - timedelta(days=220)
    round_ = LabFixture.round
    round_.opened_at, round_.closes_at, round_.collection_paused = past - timedelta(days=1), past + timedelta(days=5), False
    round_.save()
    body = json.loads((Path(__file__).parents[2] / 'v1/fixtures/new-run.json').read_text())
    body.update(collection_id=str(round_.collection_id), build_id=str(round_.build_id), round_id=str(round_.pk))
    with override_settings(PLAYTESTS_COLLECTION_ENABLED=True), patch('apps.playtests.ingestion.timezone.now', return_value=past):
        old, _ = receive_batch(body)
        note = PlaytestDecision.objects.create(round=round_, created_by=LabFixture.reviewer, evidence_run=old.run,
            question='¿Se entiende la expansión?', evidence_summary='Observación general sintética.', limitations='No son datos humanos.', decision='Probar otra explicación.', follow_up_plan='Repetir en una ronda nueva.')
    live_round = PlaytestRound.objects.create(build=LabFixture.build, label='Live fixture', question='Synthetic', collection_paused=False, closes_at=timezone.now()+timedelta(days=1))
    live_round.open()
    current = dict(body); current.update(collection_id=str(live_round.collection_id), round_id=str(live_round.pk), run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
    with override_settings(PLAYTESTS_COLLECTION_ENABLED=True):
        live, _ = receive_batch(current)
    Path(path).write_text(json.dumps({'old_run_pk':old.run_id,'live_run_pk':live.run_id,'note_pk':note.pk,'old_body':body,'old_expiry':old.run.expires_at.isoformat(),'live_expiry':live.run.expires_at.isoformat()}))
    print('Synthetic backup fixture created; identifiers not printed.')


def verify(path, output):
    data=json.loads(Path(path).read_text())
    old=PlaytestRun.objects.get(pk=data['old_run_pk']);live=PlaytestRun.objects.get(pk=data['live_run_pk'])
    assert old.expires_at.isoformat()==data['old_expiry'] and live.expires_at.isoformat()==data['live_expiry']
    from django.contrib.auth import get_user_model
    client=Client();client.force_login(get_user_model().objects.get(username='reader'))
    old_url=reverse('playtests:run',args=[old.project_id,old.round_id,old.pk])
    live_url=reverse('playtests:run',args=[live.project_id,live.round_id,live.pk])
    assert client.get(old_url).status_code==404 and client.get(live_url).status_code==200
    before=PlaytestBudget.objects.get(project_id=old.project_id);daily=(before.daily_events,before.daily_bytes)
    dry=StringIO();call_command('purge_playtests',stdout=dry);assert json.loads(dry.getvalue())['would_delete_runs']==1
    assert PlaytestRun.objects.count()==2
    actual=StringIO();call_command('purge_playtests',apply=True,stdout=actual);result=json.loads(actual.getvalue());assert result['deleted_runs']==1 and result['complete']
    note=PlaytestDecision.objects.get(pk=data['note_pk']);assert note.evidence_run_id is None and note.evidence_attached
    assert PlaytestRun.objects.count()==1 and PlaytestEvent.objects.count()==5 and PlaytestTester.objects.count()==1
    budget=PlaytestBudget.objects.get(project_id=live.project_id);assert (budget.daily_events,budget.daily_bytes)==daily
    assert budget.retained_events==5
    with override_settings(PLAYTESTS_COLLECTION_ENABLED=True):
        late=client.post('/api/playtests/v1/batches/',json.dumps(data['old_body']),content_type='application/json')
    assert late.status_code==410 and PlaytestRun.objects.count()==1
    repeated=StringIO();call_command('purge_playtests',apply=True,stdout=repeated);assert json.loads(repeated.getvalue())['deleted_runs']==0
    report={'scope':'real PostgreSQL custom-format dump restored to a separate local database','stored_expiries_preserved':True,
            'expired_hidden_before_physical_purge':True,'dry_run_did_not_delete':True,'purged_expired_runs':1,'live_runs_preserved':1,'live_events_preserved':5,
            'decision_preserved_without_reference':True,'daily_budget_not_refunded':True,'late_retry_status':410,'repeat_deleted_runs':0,'collection_in_restored_settings':settings.PLAYTESTS_COLLECTION_ENABLED,'real_participants':False}
    Path(output).write_text(json.dumps(report,indent=2));print(json.dumps(report))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--phase',choices=['seed','verify'],required=True);parser.add_argument('--fixture',required=True);parser.add_argument('--output')
    args=parser.parse_args();guard()
    if args.phase=='seed':seed(args.fixture)
    else:verify(args.fixture,args.output)
