import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:im_shared_features/e2ee.dart';

void main() {
  group('E2eeBackupCipher', () {
    final cipher = E2eeBackupCipher();
    final salt = List<int>.generate(E2eeBackupCipher.saltLength, (i) => i);
    const passphrase = 'correct horse battery staple';
    const accountId = 'account-1';
    const deviceId = 'device-1';
    const payload = <String, dynamic>{
      'schemaVersion': 1,
      'accountId': accountId,
      'sourceDeviceId': deviceId,
      'keyMaterial': {'identity': 'private-material'},
    };

    late String encrypted;

    setUpAll(() async {
      encrypted = await cipher.encrypt(
        payload: payload,
        passphrase: passphrase,
        salt: salt,
        accountId: accountId,
        sourceDeviceId: deviceId,
      );
    });

    test('round-trips an authenticated payload', () async {
      final restored = await cipher.decrypt(
        encryptedBackup: encrypted,
        passphrase: passphrase,
        salt: salt,
        accountId: accountId,
        sourceDeviceId: deviceId,
      );

      expect(restored, payload);
      expect(encrypted, isNot(contains('private-material')));
      final envelope = jsonDecode(encrypted) as Map<String, dynamic>;
      expect(envelope['version'], 1);
      expect((envelope['kdf'] as Map)['name'], 'argon2id');
      expect((envelope['cipher'] as Map)['name'], 'aes-256-gcm');
    });

    test('rejects a wrong passphrase without exposing plaintext', () async {
      await expectLater(
        cipher.decrypt(
          encryptedBackup: encrypted,
          passphrase: 'this passphrase is wrong',
          salt: salt,
          accountId: accountId,
          sourceDeviceId: deviceId,
        ),
        throwsA(isA<E2eeBackupAuthenticationException>()),
      );
    });

    test('binds the ciphertext to its account and source device', () async {
      await expectLater(
        cipher.decrypt(
          encryptedBackup: encrypted,
          passphrase: passphrase,
          salt: salt,
          accountId: 'account-2',
          sourceDeviceId: deviceId,
        ),
        throwsA(isA<E2eeBackupAuthenticationException>()),
      );
      await expectLater(
        cipher.decrypt(
          encryptedBackup: encrypted,
          passphrase: passphrase,
          salt: salt,
          accountId: accountId,
          sourceDeviceId: 'device-2',
        ),
        throwsA(isA<E2eeBackupAuthenticationException>()),
      );
    });

    test('rejects downgraded KDF parameters before decryption', () async {
      final envelope = jsonDecode(encrypted) as Map<String, dynamic>;
      (envelope['kdf'] as Map<String, dynamic>)['memoryKiB'] = 8;

      await expectLater(
        cipher.decrypt(
          encryptedBackup: jsonEncode(envelope),
          passphrase: passphrase,
          salt: salt,
          accountId: accountId,
          sourceDeviceId: deviceId,
        ),
        throwsFormatException,
      );
    });

    test('requires a meaningful passphrase and a 32-byte salt', () async {
      expect(
        () => cipher.encrypt(
          payload: payload,
          passphrase: 'too-short',
          salt: salt,
          accountId: accountId,
          sourceDeviceId: deviceId,
        ),
        throwsFormatException,
      );
      expect(
        () => cipher.encrypt(
          payload: payload,
          passphrase: passphrase,
          salt: const [1, 2, 3],
          accountId: accountId,
          sourceDeviceId: deviceId,
        ),
        throwsFormatException,
      );
    });
  });
}
