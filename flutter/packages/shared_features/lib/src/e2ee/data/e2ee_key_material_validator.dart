import 'dart:convert';

import 'package:cryptography/cryptography.dart';

/// Validates the long-term keys contained in a decrypted E2EE backup.
///
/// Rust bincode encodes each X25519 pair as 32 public-key bytes followed by
/// 32 private-key bytes. The validator derives every public key again and
/// verifies the Ed25519 signature over the signed pre-key before any restored
/// material is persisted or published.
class E2eeKeyMaterialValidator {
  E2eeKeyMaterialValidator({Cryptography? cryptography})
      : _cryptography = cryptography ?? Cryptography.instance;

  final Cryptography _cryptography;

  static const _keyPairLength = 64;
  static const _keyLength = 32;
  static const _signatureLength = 64;

  Future<void> validate(Map<String, dynamic> material) async {
    _expectExactKeys(material, const {
      'bridge_api_version',
      'identity_key_pair_bincode',
      'signing_public_key',
      'signing_private_key_bytes',
      'signed_pre_key_pair_bincode',
      'signed_pre_key_id',
      'public_bundle',
      'otk_pairs',
    });
    if (material['bridge_api_version'] != 1 ||
        material['signed_pre_key_id'] is! int ||
        (material['signed_pre_key_id'] as int) <= 0 ||
        material['otk_pairs'] is! List ||
        (material['otk_pairs'] as List).isNotEmpty) {
      throw const FormatException('Invalid E2EE backup key metadata');
    }

    final identityPair = _decodeExact(
      material['identity_key_pair_bincode'],
      _keyPairLength,
      'identity key pair',
    );
    final signedPreKeyPair = _decodeExact(
      material['signed_pre_key_pair_bincode'],
      _keyPairLength,
      'signed pre-key pair',
    );
    final signingPublic = _decodeExact(
      material['signing_public_key'],
      _keyLength,
      'signing public key',
    );
    final signingPrivate = _decodeExact(
      material['signing_private_key_bytes'],
      _keyLength,
      'signing private key',
    );
    final publicBundle = _object(material['public_bundle'], 'public bundle');
    _expectExactKeys(publicBundle, const {
      'identity_key',
      'signing_key',
      'signed_pre_key',
      'signed_pre_key_signature',
      'one_time_pre_keys',
    });
    if (publicBundle['one_time_pre_keys'] is! List ||
        (publicBundle['one_time_pre_keys'] as List).isNotEmpty) {
      throw const FormatException('Backup must not contain one-time pre-keys');
    }
    final signedPreKey = _object(
      publicBundle['signed_pre_key'],
      'signed pre-key',
    );
    _expectExactKeys(signedPreKey, const {'id', 'key'});
    if (signedPreKey['id'] != material['signed_pre_key_id']) {
      throw const FormatException('Signed pre-key identifier mismatch');
    }

    final identityPublic = _decodeExact(
      publicBundle['identity_key'],
      _keyLength,
      'identity public key',
    );
    final bundleSigningPublic = _decodeExact(
      publicBundle['signing_key'],
      _keyLength,
      'bundle signing public key',
    );
    final signedPreKeyPublic = _decodeExact(
      signedPreKey['key'],
      _keyLength,
      'signed pre-key public key',
    );
    final signatureBytes = _decodeExact(
      publicBundle['signed_pre_key_signature'],
      _signatureLength,
      'signed pre-key signature',
    );

    if (!_same(identityPair.sublist(0, _keyLength), identityPublic) ||
        !_same(signedPreKeyPair.sublist(0, _keyLength), signedPreKeyPublic) ||
        !_same(signingPublic, bundleSigningPublic)) {
      throw const FormatException('E2EE backup public key mismatch');
    }

    final x25519 = _cryptography.x25519();
    final derivedIdentity = await (await x25519.newKeyPairFromSeed(
      identityPair.sublist(_keyLength),
    ))
        .extractPublicKey();
    final derivedSignedPreKey = await (await x25519.newKeyPairFromSeed(
      signedPreKeyPair.sublist(_keyLength),
    ))
        .extractPublicKey();
    final ed25519 = _cryptography.ed25519();
    final signingPair = await ed25519.newKeyPairFromSeed(signingPrivate);
    final derivedSigningPublic = await signingPair.extractPublicKey();
    if (!_same(derivedIdentity.bytes, identityPublic) ||
        !_same(derivedSignedPreKey.bytes, signedPreKeyPublic) ||
        !_same(derivedSigningPublic.bytes, signingPublic)) {
      throw const FormatException('E2EE backup private key mismatch');
    }

    final signatureValid = await ed25519.verify(
      signedPreKeyPublic,
      signature: Signature(
        signatureBytes,
        publicKey: SimplePublicKey(
          signingPublic,
          type: KeyPairType.ed25519,
        ),
      ),
    );
    if (!signatureValid) {
      throw const FormatException('E2EE backup signature is invalid');
    }
  }

  static Map<String, dynamic> _object(Object? value, String label) {
    if (value is! Map) throw FormatException('$label must be an object');
    return value.map((key, item) => MapEntry('$key', item));
  }

  static List<int> _decodeExact(Object? value, int length, String label) {
    if (value is! String || value.isEmpty || value.length > length * 2) {
      throw FormatException('Invalid E2EE backup $label');
    }
    try {
      final bytes = base64Decode(value);
      if (bytes.length != length) {
        throw FormatException('Invalid E2EE backup $label');
      }
      return bytes;
    } on FormatException {
      rethrow;
    } catch (_) {
      throw FormatException('Invalid E2EE backup $label');
    }
  }

  static bool _same(List<int> left, List<int> right) {
    if (left.length != right.length) return false;
    var difference = 0;
    for (var index = 0; index < left.length; index++) {
      difference |= left[index] ^ right[index];
    }
    return difference == 0;
  }

  static void _expectExactKeys(
    Map<String, dynamic> value,
    Set<String> expected,
  ) {
    final actual = value.keys.toSet();
    if (actual.difference(expected).isNotEmpty ||
        expected.difference(actual).isNotEmpty) {
      throw const FormatException('E2EE backup key fields are invalid');
    }
  }
}
