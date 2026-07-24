import 'package:flutter_test/flutter_test.dart';
import 'package:im_core/core.dart';
import 'package:im_desktop/adapters/e2ee/desktop_key_store.dart';
import 'package:im_desktop/adapters/e2ee/desktop_session_store.dart';
import 'package:im_shared_features/e2ee.dart';

class _MemorySecureStorage implements SecureStoragePort {
  _MemorySecureStorage([Map<String, String>? seed])
      : values = Map<String, String>.from(seed ?? const {});

  final Map<String, String> values;

  @override
  Future<bool> containsKey(String key) async => values.containsKey(key);

  @override
  Future<void> delete(String key) async => values.remove(key);

  @override
  Future<void> deleteAll() async => values.clear();

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;
}

void main() {
  group('Desktop account-scoped E2EE vault', () {
    test('isolates key material and preserves unowned legacy keys', () async {
      final storage = _MemorySecureStorage({
        'e2ee_key_material': 'legacy-unscoped-material',
      });
      final accountA = DesktopKeyStore(accountId: 'alice', storage: storage);
      final accountB = DesktopKeyStore(accountId: 'bob', storage: storage);

      await accountA.saveKeyMaterial('alice-material');
      await accountA.saveDeviceId('alice-device');

      expect(await accountA.getKeyMaterial(), 'alice-material');
      expect(await accountA.getDeviceId(), 'alice-device');
      expect(await accountB.getKeyMaterial(), isNull);
      expect(await accountB.getDeviceId(), isNull);
      expect(storage.values['e2ee_key_material'], 'legacy-unscoped-material');
      expect(storage.values.keys, everyElement(isNot(contains('alice'))));
      expect(storage.values.keys, everyElement(isNot(contains('bob'))));
    });

    test('stores multiple device sessions without cross-account access',
        () async {
      final storage = _MemorySecureStorage();
      final accountA = DesktopSessionStore(
        accountId: 'alice',
        storage: storage,
      );
      final accountB = DesktopSessionStore(
        accountId: 'bob',
        storage: storage,
      );

      await accountA.saveSession(
        sessionId: 'p_alice_peer',
        stateBase64: 'state-peer-device-1',
        localDeviceId: 'alice-device',
        remoteUserId: 'peer',
        remoteDeviceId: 'peer-device-1',
      );
      await accountA.saveSession(
        sessionId: 'p_alice_peer',
        stateBase64: 'state-peer-device-2',
        localDeviceId: 'alice-device',
        remoteUserId: 'peer',
        remoteDeviceId: 'peer-device-2',
      );

      expect(
        await accountA.getSession(
          sessionId: 'p_alice_peer',
          localDeviceId: 'alice-device',
          remoteUserId: 'peer',
          remoteDeviceId: 'peer-device-1',
        ),
        'state-peer-device-1',
      );
      expect(
        await accountA.getSession(
          sessionId: 'p_alice_peer',
          localDeviceId: 'alice-device',
          remoteUserId: 'peer',
          remoteDeviceId: 'peer-device-2',
        ),
        'state-peer-device-2',
      );
      expect(
        await accountB.getSession(
          sessionId: 'p_alice_peer',
          localDeviceId: 'alice-device',
          remoteUserId: 'peer',
          remoteDeviceId: 'peer-device-1',
        ),
        isNull,
      );
    });

    test('isolates metadata and stable device identity by account', () async {
      final storage = _MemorySecureStorage();
      final accountA = E2eeMetaStore(storage, namespace: 'account-a-hash');
      final accountB = E2eeMetaStore(storage, namespace: 'account-b-hash');

      final firstA = await accountA.getOrCreateDeviceId();
      final secondA = await accountA.getOrCreateDeviceId();
      final deviceB = await accountB.getOrCreateDeviceId();
      await accountA.setSessionStatus('session-1', 'encrypted');

      expect(firstA, secondA);
      expect(deviceB, isNot(firstA));
      expect(await accountA.getSessionStatus('session-1'), 'encrypted');
      expect(await accountB.getSessionStatus('session-1'), 'plaintext');
    });
  });
}
