import 'dart:convert';

import 'package:cryptography/cryptography.dart';

class E2eeBackupAuthenticationException implements Exception {
  const E2eeBackupAuthenticationException();

  @override
  String toString() => 'E2EE backup authentication failed';
}

/// Password-based authenticated encryption for an account key backup.
///
/// The server receives only the salt and the JSON envelope returned by
/// [encrypt]. Account and source-device identifiers are bound as AES-GCM AAD,
/// so moving a backup to a different account or device context fails closed.
class E2eeBackupCipher {
  E2eeBackupCipher({Cryptography? cryptography})
      : _cryptography = cryptography ?? Cryptography.instance;

  final Cryptography _cryptography;

  static const int formatVersion = 1;
  static const int saltLength = 32;
  static const int nonceLength = 12;
  static const int macLength = 16;
  static const int maxPlaintextBytes = 64 * 1024;
  static const int minPassphraseRunes = 12;

  static const int argonMemoryKib = 19 * 1024;
  static const int argonIterations = 2;
  static const int argonParallelism = 1;
  static const int derivedKeyLength = 32;

  Future<String> encrypt({
    required Map<String, dynamic> payload,
    required String passphrase,
    required List<int> salt,
    required String accountId,
    required String sourceDeviceId,
  }) async {
    _validateContext(
      passphrase: passphrase,
      salt: salt,
      accountId: accountId,
      sourceDeviceId: sourceDeviceId,
    );
    final clearText = utf8.encode(jsonEncode(payload));
    if (clearText.isEmpty || clearText.length > maxPlaintextBytes) {
      throw const FormatException('E2EE backup payload size is invalid');
    }

    final secretKey = await _deriveKey(passphrase, salt);
    try {
      final aes = _cryptography.aesGcm(secretKeyLength: derivedKeyLength);
      final secretBox = await aes.encrypt(
        clearText,
        secretKey: secretKey,
        aad: _aad(accountId, sourceDeviceId),
      );
      return jsonEncode({
        'version': formatVersion,
        'kdf': {
          'name': 'argon2id',
          'memoryKiB': argonMemoryKib,
          'iterations': argonIterations,
          'parallelism': argonParallelism,
          'hashLength': derivedKeyLength,
        },
        'cipher': {
          'name': 'aes-256-gcm',
          'nonce': base64Encode(secretBox.nonce),
          'ciphertext': base64Encode(secretBox.cipherText),
          'mac': base64Encode(secretBox.mac.bytes),
        },
      });
    } finally {
      secretKey.destroy();
    }
  }

  Future<Map<String, dynamic>> decrypt({
    required String encryptedBackup,
    required String passphrase,
    required List<int> salt,
    required String accountId,
    required String sourceDeviceId,
  }) async {
    _validateContext(
      passphrase: passphrase,
      salt: salt,
      accountId: accountId,
      sourceDeviceId: sourceDeviceId,
    );
    final envelope = _decodeObject(encryptedBackup, 'E2EE backup envelope');
    _expectExactKeys(envelope, const {'version', 'kdf', 'cipher'});
    if (envelope['version'] != formatVersion) {
      throw const FormatException('Unsupported E2EE backup version');
    }
    _validateKdf(_asObject(envelope['kdf'], 'E2EE backup KDF'));
    final cipher = _asObject(envelope['cipher'], 'E2EE backup cipher');
    _expectExactKeys(cipher, const {'name', 'nonce', 'ciphertext', 'mac'});
    if (cipher['name'] != 'aes-256-gcm') {
      throw const FormatException('Unsupported E2EE backup cipher');
    }

    final nonce = _decodeBase64(cipher['nonce'], nonceLength, 'nonce');
    final cipherText = _decodeBase64Range(
      cipher['ciphertext'],
      1,
      maxPlaintextBytes,
      'ciphertext',
    );
    final mac = _decodeBase64(cipher['mac'], macLength, 'mac');
    final secretKey = await _deriveKey(passphrase, salt);
    try {
      final aes = _cryptography.aesGcm(secretKeyLength: derivedKeyLength);
      final clearText = await aes.decrypt(
        SecretBox(cipherText, nonce: nonce, mac: Mac(mac)),
        secretKey: secretKey,
        aad: _aad(accountId, sourceDeviceId),
      );
      if (clearText.isEmpty || clearText.length > maxPlaintextBytes) {
        throw const FormatException('E2EE backup payload size is invalid');
      }
      return _decodeObject(
        utf8.decode(clearText, allowMalformed: false),
        'E2EE backup payload',
      );
    } on SecretBoxAuthenticationError {
      throw const E2eeBackupAuthenticationException();
    } on FormatException {
      rethrow;
    } catch (_) {
      throw const E2eeBackupAuthenticationException();
    } finally {
      secretKey.destroy();
    }
  }

  Future<SecretKey> _deriveKey(String passphrase, List<int> salt) {
    return _cryptography
        .argon2id(
          parallelism: argonParallelism,
          memory: argonMemoryKib,
          iterations: argonIterations,
          hashLength: derivedKeyLength,
        )
        .deriveKeyFromPassword(password: passphrase, nonce: salt);
  }

  static List<int> _aad(String accountId, String sourceDeviceId) {
    return utf8.encode(
      'im-e2ee-key-backup:v$formatVersion:$accountId:$sourceDeviceId',
    );
  }

  static void _validateContext({
    required String passphrase,
    required List<int> salt,
    required String accountId,
    required String sourceDeviceId,
  }) {
    if (passphrase.runes.length < minPassphraseRunes) {
      throw const FormatException('E2EE backup passphrase is too short');
    }
    if (salt.length != saltLength) {
      throw const FormatException('E2EE backup salt must be 32 bytes');
    }
    if (accountId.trim().isEmpty || accountId.length > 128) {
      throw const FormatException('E2EE backup account context is invalid');
    }
    if (sourceDeviceId.trim().isEmpty || sourceDeviceId.length > 64) {
      throw const FormatException('E2EE backup device context is invalid');
    }
  }

  static void _validateKdf(Map<String, dynamic> kdf) {
    _expectExactKeys(
      kdf,
      const {
        'name',
        'memoryKiB',
        'iterations',
        'parallelism',
        'hashLength',
      },
    );
    if (kdf['name'] != 'argon2id' ||
        kdf['memoryKiB'] != argonMemoryKib ||
        kdf['iterations'] != argonIterations ||
        kdf['parallelism'] != argonParallelism ||
        kdf['hashLength'] != derivedKeyLength) {
      throw const FormatException('Unsupported E2EE backup KDF parameters');
    }
  }

  static Map<String, dynamic> _decodeObject(String value, String label) {
    if (value.isEmpty || value.length > maxPlaintextBytes * 2) {
      throw FormatException('$label size is invalid');
    }
    try {
      return _asObject(jsonDecode(value), label);
    } on FormatException {
      rethrow;
    } catch (_) {
      throw FormatException('$label is invalid');
    }
  }

  static Map<String, dynamic> _asObject(Object? value, String label) {
    if (value is! Map) throw FormatException('$label must be an object');
    return value.map((key, item) => MapEntry('$key', item));
  }

  static void _expectExactKeys(
    Map<String, dynamic> value,
    Set<String> expected,
  ) {
    if (value.keys.toSet().difference(expected).isNotEmpty ||
        expected.difference(value.keys.toSet()).isNotEmpty) {
      throw const FormatException('E2EE backup envelope fields are invalid');
    }
  }

  static List<int> _decodeBase64(Object? value, int length, String label) {
    return _decodeBase64Range(value, length, length, label);
  }

  static List<int> _decodeBase64Range(
    Object? value,
    int minLength,
    int maxLength,
    String label,
  ) {
    if (value is! String || value.isEmpty || value.length > maxLength * 2) {
      throw FormatException('E2EE backup $label is invalid');
    }
    try {
      final bytes = base64Decode(value);
      if (bytes.length < minLength || bytes.length > maxLength) {
        throw FormatException('E2EE backup $label length is invalid');
      }
      return bytes;
    } on FormatException {
      rethrow;
    } catch (_) {
      throw FormatException('E2EE backup $label is invalid');
    }
  }
}
