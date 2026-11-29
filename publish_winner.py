"""Finalize the queue's adjudicated first winner on Google Cloud. No wallet access."""
import argparse
import json
import os
import re
import urllib.request
from urllib.error import HTTPError
from urllib.parse import urlencode, quote

from research.protocol import canonical, digest, require
from research.verify import verify_bundle

BUCKET = 'rsi-verifier-evidence-vocal-spirit-516006-c0'
ROUND = 'hutter-enwik9-v1'
PREFIX = 'pnp-awards/' + ROUND + '/'
DECISION = PREFIX + 'first-verified.json'
WINNER = PREFIX + 'winner.json'


def award_for(decision, policy, trusted_policy):
    require(digest(policy) == trusted_policy and 'machine_attestation' in policy, 'Unapproved replay policy')
    result = verify_bundle(decision['bundle'], policy)
    record = decision['recordBytesAtSubmission']
    require(result['kind'] == 'improvement' and result['benchmark_version'] == ROUND
            and result['mission_id'] == 'hutter-prize' and type(record) is int
            and 0 < result['total_bytes'] < record <= 100424672, 'Submission did not beat the standing record')
    require(result['id'] == decision['firstVerifiedSubmissionId'] and
            result['github_id'] == decision['authenticatedGithubId'], 'Queue winner or submitter identity mismatch')
    return {'round': ROUND, 'recordBytesAtSubmission': record, 'result': result}


def publish(generation):
    require(re.fullmatch(r'[1-9][0-9]*', generation), 'Invalid object generation')
    meta = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token',
                                  headers={'Metadata-Flavor': 'Google'})
    with urllib.request.urlopen(meta, timeout=5) as response:
        token = json.load(response)['access_token']
    headers = {'Authorization': 'Bearer ' + token}
    base = 'https://storage.googleapis.com/storage/v1/b/' + BUCKET + '/o/'

    def read(name, generation=None):
        query = {'alt': 'media'}
        if generation:
            query['generation'] = generation
        req = urllib.request.Request(base + quote(name, safe='') + '?' + urlencode(query), headers=headers)
        with urllib.request.urlopen(req, timeout=20) as response:
            data = response.read(262145)
            require(len(data) <= 262144, 'Oversized cloud record')
            return json.loads(data)

    decision = read(DECISION, generation)
    award = award_for(decision, decision['policy'], os.environ['HUTTER_POLICY_SHA256'])
    query = urlencode({'uploadType': 'media', 'name': WINNER, 'ifGenerationMatch': '0'})
    url = 'https://storage.googleapis.com/upload/storage/v1/b/' + BUCKET + '/o?' + query
    req = urllib.request.Request(url, data=canonical(award), headers={**headers, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=20):
            pass
    except HTTPError as exc:
        if exc.code != 412 or read(WINNER) != award:
            raise
    print('Verified winner ' + award['result']['id'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('generation', help='Generation of the trusted queue decision in GCS')
    publish(parser.parse_args().generation)
