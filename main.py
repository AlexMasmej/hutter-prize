"""Cloud Storage finalize trigger for the PNP winner publisher."""
import functions_framework

from publish_winner import BUCKET, DECISION, publish


@functions_framework.cloud_event
def publish_verified_winner(event):
    obj = event.data
    if (event['type'] == 'google.cloud.storage.object.v1.finalized'
            and obj.get('bucket') == BUCKET and obj.get('name') == DECISION):
        publish(str(obj['generation']))
