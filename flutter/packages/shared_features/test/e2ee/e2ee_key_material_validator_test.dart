import 'dart:convert';

import 'package:cryptography/cryptography.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:im_shared_features/e2ee.dart';

void main() {
  late Map<String, dynamic> validMaterial;

  setUpAll(() async {
    validMaterial = await _makeMaterial();
  });

  test('accepts internally consistent long-term recovery material', () async {
    await E2eeKeyMaterialValidator().validate(validMaterial);
  });

  test('rejects a private key that does not match its public key', () async {
    final material = _clone(validMaterial);
    final pair = base64Decode(material['identity_key_pair_bincode'] as String);
    pair[40] ^= 0x40;
    material['identity_key_pair_bincode'] = base64Encode(pair);

    await expectLater(
      E2eeKeyMaterialValidator().validate(material),
      throwsFormatException,
    );
  });

  test('rejects an invalid signed pre-key signature', () async {
    final material = _clone(validMaterial);
    final publicBundle =
        material['public_bundle'] as Map<String, dynamic>;
    final signature =
        base64Decode(publicBundle['signed_pre_key_signature'] as String);
    signature[0] ^= 0x01;
    publicBundle['signed_pre_key_signature'] = base64Encode(signature);

    await expectLater(
      E2eeKeyMaterialValidator().validate(material),
      throwsFormatException,
    );
  });

  test('rejects one-time pre-keys in a recovery backup', () async {
    final material = _clone(validMaterial);
    material['otk_pairs'] = [
      {'id': 1, 'key_pair_bincode': base64Encode(List<int>.filled(64, 1))},
    ];

    await expectLater(
      E2eeKeyMaterialValidator().validate(material),
      throwsFormatException,
    );
  });
}

Future<Map<String, dynamic>> _makeMaterial() async {
  final cryptography = Cryptography.instance;
  final x25519 = cryptography.x25519();
  final identity = await x25519.newKeyPair();
  final signedPreKey = await x25519.newKeyPair();
  final identityData = await identity.extract();
  final signedPreKeyData = await signedPreKey.extract();
  final identityPublic = await identity.extractPublicKey();
  final signedPreKeyPublic = await signedPreKey.extractPublicKey();

  final ed25519 = cryptography.ed25519();
  final signing = await ed25519.newKeyPair();
  final signingData = await signing.extract();
  final signingPublic = await signing.extractPublicKey();
  final signature = await ed25519.sign(
    signedPreKeyPublic.bytes,
    keyPair: signing,
  );

  return {
    'bridge_api_version': 1,
    'identity_key_pair_bincode': base64Encode([
      ...identityPublic.bytes,
      ...identityData.bytes,
    ]),
    'signing_public_key': base64Encode(signingPublic.bytes),
    'signing_private_key_bytes': base64Encode(signingData.bytes),
    'signed_pre_key_pair_bincode': base64Encode([
      ...signedPreKeyPublic.bytes,
      ...signedPreKeyData.bytes,
    ]),
    'signed_pre_key_id': 1,
    'public_bundle': {
      'identity_key': base64Encode(identityPublic.bytes),
      'signing_key': base64Encode(signingPublic.bytes),
      'signed_pre_key': {
        'id': 1,
        'key': base64Encode(signedPreKeyPublic.bytes),
      },
      'signed_pre_key_signature': base64Encode(signature.bytes),
      'one_time_pre_keys': const <Object>[],
    },
    'otk_pairs': const <Object>[],
  };
}

Map<String, dynamic> _clone(Map<String, dynamic> value) {
  return jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
}
