import 'package:flutter_test/flutter_test.dart';
import 'package:im_web/features/e2ee/data/e2ee_key_store.dart';
import 'package:im_web/features/e2ee/data/e2ee_sent_message_cache_impl.dart';
import 'package:im_web/features/e2ee/data/e2ee_session_store.dart';

import '../../helpers/fakes.dart';

void main() {
  test('Web E2EE key vault isolates accounts sharing one browser origin',
      () async {
    final storage = FakeSecureStoragePort();
    final alice = E2eeKeyStore(accountId: 'alice', storage: storage);
    final bob = E2eeKeyStore(accountId: 'bob', storage: storage);
    await alice.init();
    await bob.init();

    await alice.saveKeyMaterial('alice-key-material');
    await alice.savePublicBundle('alice-public');
    await alice.saveDeviceId('alice-device');

    expect(await bob.getKeyMaterial(), isNull);
    expect(await bob.getPublicBundle(), isNull);
    expect(await bob.getDeviceId(), isNull);

    await bob.saveKeyMaterial('bob-key-material');
    await alice.clearAll();
    expect(await alice.getKeyMaterial(), isNull);
    expect(await bob.getKeyMaterial(), 'bob-key-material');
  });

  test('Web ratchet session vault isolates identical session coordinates',
      () async {
    final storage = FakeSecureStoragePort();
    final alice = E2eeSessionStore(accountId: 'alice', storage: storage);
    final bob = E2eeSessionStore(accountId: 'bob', storage: storage);
    await alice.init();
    await bob.init();

    await alice.saveSession(
      sessionId: 'conversation-1',
      stateBase64: 'alice-ratchet',
      localDeviceId: 'device-1',
      remoteUserId: 'peer',
      remoteDeviceId: 'peer-device',
    );
    expect(
      await bob.getSession(
        sessionId: 'conversation-1',
        localDeviceId: 'device-1',
        remoteUserId: 'peer',
        remoteDeviceId: 'peer-device',
      ),
      isNull,
    );

    await bob.saveSession(
      sessionId: 'conversation-1',
      stateBase64: 'bob-ratchet',
      localDeviceId: 'device-1',
      remoteUserId: 'peer',
      remoteDeviceId: 'peer-device',
    );
    await alice.clearAll();
    expect(
      await bob.getSession(
        sessionId: 'conversation-1',
        localDeviceId: 'device-1',
        remoteUserId: 'peer',
        remoteDeviceId: 'peer-device',
      ),
      'bob-ratchet',
    );
  });

  test('Web sent plaintext cache isolates accounts and clear scope', () async {
    final storage = FakeSecureStoragePort();
    final alice = SecureSentMessageCacheStorage(
      accountId: 'alice',
      storage: storage,
    );
    final bob = SecureSentMessageCacheStorage(
      accountId: 'bob',
      storage: storage,
    );
    await alice.write('same-message', {
      'plaintext': 'alice-text',
      'e2eeSessionId': 'session-1',
    });
    await bob.write('same-message', {
      'plaintext': 'bob-text',
      'e2eeSessionId': 'session-1',
    });

    expect((await alice.read('same-message'))?['plaintext'], 'alice-text');
    expect((await bob.read('same-message'))?['plaintext'], 'bob-text');
    await alice.clearAll();
    expect(await alice.read('same-message'), isNull);
    expect((await bob.read('same-message'))?['plaintext'], 'bob-text');
  });
}
