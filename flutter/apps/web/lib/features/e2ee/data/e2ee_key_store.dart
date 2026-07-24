import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:im_core/core.dart';
import 'package:im_shared_features/e2ee.dart' as shared;

/// Account-scoped Web E2EE key vault backed by Web Crypto secure storage.
///
/// The legacy global IndexedDB database is deliberately not auto-migrated:
/// it contains no trustworthy account owner marker, so assigning it to the
/// next signed-in account could disclose another user's identity keys.
class E2eeKeyStore implements shared.E2eeKeyStore {
  E2eeKeyStore({
    required String accountId,
    required SecureStoragePort storage,
  })  : _storage = storage,
        _namespace = _accountNamespace(accountId);

  final SecureStoragePort _storage;
  final String _namespace;

  String get _keyMaterialKey => '$_namespace:key_material';
  String get _deviceIdKey => '$_namespace:device_id';
  String get _publicBundleKey => '$_namespace:public_bundle';

  @override
  Future<void> init() async {}

  @override
  Future<void> saveKeyMaterial(String base64Bundle) {
    return _storage.write(_keyMaterialKey, base64Bundle);
  }

  @override
  Future<String?> getKeyMaterial() => _storage.read(_keyMaterialKey);

  @override
  Future<void> markOneTimePreKeyConsumed(int oneTimePreKeyId) async {
    final raw = await getKeyMaterial();
    if (raw == null) return;
    final keyMaterial = jsonDecode(raw) as Map<String, dynamic>;
    final otkPairs = keyMaterial['otk_pairs'] as List<dynamic>? ?? const [];
    keyMaterial['otk_pairs'] = otkPairs
        .where(
          (entry) =>
              entry is! Map<String, dynamic> || entry['id'] != oneTimePreKeyId,
        )
        .toList();
    final publicBundle = keyMaterial['public_bundle'];
    if (publicBundle is Map<String, dynamic>) {
      final publicOtks =
          publicBundle['one_time_pre_keys'] as List<dynamic>? ?? const [];
      publicBundle['one_time_pre_keys'] = publicOtks
          .where(
            (entry) => entry is! Map<String, dynamic> ||
                entry['id'] != oneTimePreKeyId,
          )
          .toList();
    }
    await saveKeyMaterial(jsonEncode(keyMaterial));
  }

  @override
  Future<void> saveDeviceId(String deviceId) {
    return _storage.write(_deviceIdKey, deviceId);
  }

  @override
  Future<String?> getDeviceId() => _storage.read(_deviceIdKey);

  @override
  Future<void> savePublicBundle(String bundleJson) {
    return _storage.write(_publicBundleKey, bundleJson);
  }

  @override
  Future<String?> getPublicBundle() => _storage.read(_publicBundleKey);

  @override
  Future<void> clearKeyMaterial() async {
    await _storage.delete(_keyMaterialKey);
    await _storage.delete(_publicBundleKey);
  }

  @override
  Future<void> clearAll() async {
    await _storage.delete(_keyMaterialKey);
    await _storage.delete(_publicBundleKey);
    await _storage.delete(_deviceIdKey);
  }

  @override
  void dispose() {}

  static String _accountNamespace(String accountId) {
    final normalized = accountId.trim();
    if (normalized.isEmpty) {
      throw ArgumentError.value(accountId, 'accountId', 'must not be empty');
    }
    final digest = sha256.convert(utf8.encode(normalized));
    return 'im:e2ee:web:$digest';
  }
}
