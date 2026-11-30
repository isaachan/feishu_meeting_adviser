"""Bot-specific reliable operations API. No model or Feishu dependencies."""
import json
import threading

from .control import ControlPlane, record_effect
from .errors import StateError


class BotControlApi:
    def __init__(self, api):
        self.api = api
        self.control = ControlPlane(api.store)
        self._locks = {}
        self._guard = threading.Lock()

    def enqueue(self, body):
        from .api import ApiError
        try:
            args = body.get('arguments', {})
            action = body.get('action')
            allowed = {
                'join': {'meeting_no', 'password', 'instance_key'},
                'subscribe': {'meeting_no', 'session_id', 'instance_key'}, 'end': {'session_id'},
                'approve': {'request_no'}, 'deny': {'request_no'},
                'revoke': {'request_no'}, 'unsubscribe': {'request_no'},
            }
            if (action not in allowed or not isinstance(args, dict)
                    or set(args) - allowed[action]
                    or len(json.dumps(args)) > 4096):
                raise ValueError('invalid arguments')
            if action in ('join', 'subscribe'):
                number = args.get('meeting_no')
                if not isinstance(number, str) or not number.isascii() or not number.isdigit() or len(number) != 9:
                    raise ValueError('invalid meeting number')
            elif action == 'end':
                if not isinstance(args.get('session_id'), str) or not args['session_id']:
                    raise ValueError('missing session')
            elif type(args.get('request_no')) is not int or args['request_no'] <= 0:
                raise ValueError('invalid request number')
            row = self.control.enqueue(body.get('operation_id'), body.get('actor'), action,
                                       args, now=self.api.clock())
            return {'operation_id': row['operation_id'], 'state': row['state']}
        except ValueError:
            raise ApiError(400, 'bad_message', 'invalid Bot operation') from None
        except StateError:
            raise ApiError(409, 'operation_conflict', 'operation id reused') from None

    def execute(self, operation_id):
        from .api import ApiError
        with self._guard:
            lock = self._locks.setdefault(operation_id, threading.Lock())
        with lock:
            try:
                row = self.control.operation(operation_id)
            except StateError:
                raise ApiError(404, 'not_found', 'unknown operation') from None
            if row['state'] != 'pending':
                return {'state': row['state']}
            try:
                if row['effect']:
                    result = json.loads(row['effect'])
                    if row['action'] == 'join':
                        result = self.api._session_response(
                            self.api.store.require_session(result['session_id']), existing=True)
                elif self.api.clock() - row['created_at'] > 600:
                    raise ApiError(409, 'stale_card', 'operation expired before execution')
                else:
                    result = self._perform(row)
                if row['effect'] and row['action'] in ('subscribe','approve','deny','revoke','unsubscribe'):
                    with self.api.store._lock:
                        subscription = self.api.store.db.execute(
                            'SELECT state FROM subscriptions WHERE request_no=?',
                            (result.get('request_no'),)).fetchone()
                    if subscription:
                        result['state'] = subscription['state']
                result.pop('recorder_command_args', None)
                self.control.finish(operation_id, 'succeeded', {'result': result}, now=self.api.clock())
            except ApiError as exc:
                state = 'authorization_required' if exc.code == 'authorization_required' else 'failed'
                self.control.finish(operation_id, state,
                                    {'error': {'code': exc.code, **exc.extra}}, now=self.api.clock())
            return {'state': self.control.operation(operation_id)['state']}

    def _perform(self, row):
        actor, action = row['actor'], row['action']
        args = json.loads(row['arguments'])
        op = row['operation_id']
        if action == 'join':
            return self.api.create_session({'owner_open_id': actor,
                'meeting_ref': {'no': args['meeting_no'], 'password': args.get('password', ''),
                                'instance_key': args.get('instance_key')},
                '_bot_operation_id': op})
        if action == 'subscribe':
            return self.api.create_subscription({'subscriber_open_id': actor,
                'meeting_no': args['meeting_no'], 'session_id': args.get('session_id'),
                'instance_key':args.get('instance_key'),
                '_bot_operation_id': op})
        if action == 'end':
            result = self.api.end_session(args['session_id'], {'owner_open_id': actor})
        elif action in ('approve', 'deny'):
            result = self.api.decide_subscription(args['request_no'],
                {'owner_open_id': actor, 'decision': 'approve' if action == 'approve' else 'deny',
                 '_bot_operation_id':op})
        else:
            field = 'owner_open_id' if action == 'revoke' else 'subscriber_open_id'
            result = self.api.revoke_subscription(args['request_no'], {field: actor, '_bot_operation_id':op})
        with self.api.store.unit_of_work() as tx:
            record_effect(tx, op, result)
        return result
