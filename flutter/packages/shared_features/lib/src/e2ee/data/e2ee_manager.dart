import 'dart:convert';
import 'dart:math';

import 'package:im_core/core.dart';
import 'e2ee_api.dart';
import 'e2ee_backup_cipher.dart';
import 'e2ee_key_material_validator.dart';
import 'e2ee_key_store.dart';
import 'e2ee_meta_store.dart';
import 'e2ee_otk_allocator.dart';
import 'e2ee_session_store.dart';

/// Core E2EE orchestrator.
///
/// Thin wrapper over the Rust SessionManager (via [E2eeBridge]).
/// Handles: negotiation flow, storage coordination, device registration.
class E2eeManager {
  E2eeManager({
    required this.adapter,
    required this.api,
    required this.keyStore,
    required this.sessionStore,
    required this.metaStore,
    required this.currentUserId,
    E2eeBackupCipher? backupCipher,
    E2eeKeyMaterialValidator? keyMaterialValidator,
  })  : backupCipher = backupCipher ?? E2eeBackupCipher(),
        keyMaterialValidator =
            keyMaterialValidator ?? E2eeKeyMaterialValidator();

  final E2eeBridge adapter;
  final E2eeApi api;
  final E2eeKeyStore keyStore;
  final E2eeSessionStore sessionStore;
  final E2eeMetaStore metaStore;
  final String? currentUserId;
  final E2eeBackupCipher backupCipher;
  final E2eeKeyMaterialValidator keyMaterialValidator;

  static const _otkCount = 100;
  static const _otkReplenishThreshold = 20;
  static const _backupPayloadVersion = 1;
  static const _backupFormat = 'argon2id-aes256gcm-v1';
  static const _recoveryPolicy = 'identity-only-v1';

  late String _deviceId;
  bool _initialized = false;
  Future<void>? _initFuture;

  /// Track sessions currently loaded in the runtime to avoid duplicate
  /// restore.
  final _loadedSessions = <String>{};

  // ---------------------------------------------------------------------------
  // Initialization
  // ---------------------------------------------------------------------------

  Future<void> init() async {
    if (_initialized) return;
    final existingInit = _initFuture;
    if (existingInit != null) {
      await existingInit;
      return;
    }
    _initFuture = _doInit();
    await _initFuture;
  }

  Future<void> _doInit() async {
    await keyStore.init();
    await sessionStore.init();
    _deviceId = await metaStore.getOrCreateDeviceId();
    _initialized = true;
  }

  // ---------------------------------------------------------------------------
  // Device Registration
  // ---------------------------------------------------------------------------

  /// Check if key material exists in KeyStore.
  /// - If not: generate 100 OTKs via FRB, upload to server, save to local
  ///   storage, clear old sessions.
  /// - If yes: heartbeat + replenish OTK if < 20.
  Future<String> ensureDeviceRegistered() async {
    await init();

    final existingKeys = await keyStore.getKeyMaterial();

    if (existingKeys == null) {
      // Generate fresh key bundle via FRB.
      final bundleJson = await adapter.generateKeyBundleJson(_otkCount);
      final publicBundle = bundleJson['public_bundle'] as Map<String, dynamic>;

      // Publish before committing local state. If the request fails, a retry
      // uses the same device ID and cannot leave an apparently registered
      // local key bundle that the server has never accepted.
      final otkPairs = bundleJson['otk_pairs'] as List<dynamic>;
      final publishedIds = otkPairs
          .map((otk) => (otk as Map<String, dynamic>)['id'] as int)
          .toList();

      await api.uploadBundle({
        'deviceId': _deviceId,
        'identityKey': publicBundle['identity_key'],
        'signingIdentityKey': publicBundle['signing_key'],
        'signedPreKey':
            (publicBundle['signed_pre_key'] as Map<String, dynamic>)['key'],
        'signedPreKeySignature': publicBundle['signed_pre_key_signature'],
        'oneTimePreKeys': publicBundle['one_time_pre_keys'],
      });

      await keyStore.saveKeyMaterial(jsonEncode(bundleJson));
      await keyStore.saveDeviceId(_deviceId);
      await keyStore.savePublicBundle(jsonEncode(publicBundle));
      await metaStore.setPublishedOtkIds(_deviceId, publishedIds);

      // New key material invalidates all existing sessions.
      await sessionStore.clearAll();
    } else {
      // Device already registered -- heartbeat + OTK replenishment.
      try {
        await api.heartbeatDevice(_deviceId);
      } catch (_) {
        // Heartbeat failure is non-fatal; continue with local state.
      }

      await _refillOpkIfServerLow(existingKeys);
    }

    return _deviceId;
  }

  Future<void> _refillOpkIfServerLow(String existingKeys) async {
    try {
      final status = await api.getOpkStatus(_deviceId);
      final isLow = status['lowWatermark'] as bool? ?? false;
      final count = status['count'] as int? ?? 0;
      if (!isLow && count >= _otkReplenishThreshold) return;

      final keyMaterial = jsonDecode(existingKeys) as Map<String, dynamic>;
      final freshBundle = await adapter.generateKeyBundleJson(_otkCount);
      final existingOtkPairs = List<dynamic>.from(
        keyMaterial['otk_pairs'] as List<dynamic>? ?? const [],
      );
      final publicBundle = keyMaterial['public_bundle'] as Map<String, dynamic>;
      final freshPublicBundle =
          freshBundle['public_bundle'] as Map<String, dynamic>;
      final existingPublicOpks = List<dynamic>.from(
        publicBundle['one_time_pre_keys'] as List<dynamic>? ?? const [],
      );
      final publishedIds = await metaStore.getPublishedOtkIds(_deviceId);
      final allocated = E2eeOtkAllocator.allocate(
        freshPrivatePairs: _mapList(freshBundle['otk_pairs']),
        freshPublicKeys: _mapList(freshPublicBundle['one_time_pre_keys']),
        existingPrivateIds: existingOtkPairs.map(_otkId),
        publishedIds: publishedIds,
      );

      keyMaterial['otk_pairs'] = [
        ...existingOtkPairs,
        ...allocated.privatePairs,
      ];
      publicBundle['one_time_pre_keys'] = [
        ...existingPublicOpks,
        ...allocated.publicKeys,
      ];

      await keyStore.saveKeyMaterial(jsonEncode(keyMaterial));
      await keyStore.savePublicBundle(jsonEncode(publicBundle));
      await api.refillOpk({
        'deviceId': _deviceId,
        'oneTimePreKeys': allocated.publicKeys,
      });
      await metaStore.setPublishedOtkIds(
        _deviceId,
        allocated.publishedIds,
      );
    } catch (_) {
      // OPK replenishment failure is non-fatal; the server will mark SPK fallback.
    }
  }

  static List<Map<String, dynamic>> _mapList(Object? value) {
    if (value is! List) {
      throw const FormatException('E2EE OTK batch must be a list');
    }
    return value
        .map((entry) {
          if (entry is! Map) {
            throw const FormatException('E2EE OTK entry must be an object');
          }
          return entry.map((key, item) => MapEntry('$key', item));
        })
        .toList();
  }

  static int _otkId(Object? value) {
    if (value is! Map || value['id'] is! int) {
      throw const FormatException('E2EE OTK entry has no valid ID');
    }
    return value['id'] as int;
  }

  // ---------------------------------------------------------------------------
  // Encrypted backup and device recovery
  // ---------------------------------------------------------------------------

  /// Creates an account-bound, password-encrypted backup of long-term E2EE
  /// identity material. One-time pre-keys and ratchet sessions are never
  /// included, so restoring cannot reuse consumed keys or rewind a session.
  Future<void> createKeyBackup(String passphrase) async {
    final accountId = _requiredAccountId();
    await ensureDeviceRegistered();
    final rawMaterial = await keyStore.getKeyMaterial();
    if (rawMaterial == null) {
      throw StateError('E2EE key material is unavailable');
    }
    final material = _longTermBackupMaterial(_object(
      jsonDecode(rawMaterial),
      'E2EE key material',
    ));
    await keyMaterialValidator.validate(material);

    final salt = List<int>.generate(
      E2eeBackupCipher.saltLength,
      (_) => Random.secure().nextInt(256),
    );
    final encryptedBackup = await backupCipher.encrypt(
      payload: {
        'version': _backupPayloadVersion,
        'accountId': accountId,
        'sourceDeviceId': _deviceId,
        'recoveryPolicy': _recoveryPolicy,
        'keyMaterial': material,
      },
      passphrase: passphrase,
      salt: salt,
      accountId: accountId,
      sourceDeviceId: _deviceId,
    );
    await api.uploadKeyBackup({
      'deviceId': _deviceId,
      'encryptedBackup': encryptedBackup,
      'salt': base64Encode(salt),
      'backupVersion': _backupPayloadVersion,
    });
  }

  /// Restores the backed-up identity onto a newly generated device ID.
  ///
  /// Existing source/current devices are revoked before the recovered keys are
  /// committed locally. Fresh OTKs are generated and all ratchet sessions are
  /// cleared; historical messages follow the product's identity-only recovery
  /// policy and are not decrypted from a backed-up ratchet state.
  Future<String> restoreKeyBackup(String passphrase) async {
    await init();
    final accountId = _requiredAccountId();
    final oldDeviceId = _deviceId;
    final activeDevices = await listOwnDevices();
    final response = await api.getKeyBackup();
    _expectExactKeys(response, const {
      'sourceDeviceId',
      'encryptedBackup',
      'salt',
      'backupVersion',
      'backupFormat',
      'updatedAt',
    });
    final sourceDeviceId = _requiredString(
      response['sourceDeviceId'],
      'sourceDeviceId',
      maxLength: 64,
    );
    final encryptedBackup = _requiredString(
      response['encryptedBackup'],
      'encryptedBackup',
      maxLength: E2eeBackupCipher.maxPlaintextBytes * 2,
    );
    if (response['backupVersion'] != _backupPayloadVersion ||
        response['backupFormat'] != _backupFormat) {
      throw const FormatException('Unsupported E2EE backup format');
    }
    final salt = _decodeBase64Exact(
      response['salt'],
      E2eeBackupCipher.saltLength,
      'salt',
    );
    final payload = await backupCipher.decrypt(
      encryptedBackup: encryptedBackup,
      passphrase: passphrase,
      salt: salt,
      accountId: accountId,
      sourceDeviceId: sourceDeviceId,
    );
    _expectExactKeys(payload, const {
      'version',
      'accountId',
      'sourceDeviceId',
      'recoveryPolicy',
      'keyMaterial',
    });
    if (payload['version'] != _backupPayloadVersion ||
        payload['accountId'] != accountId ||
        payload['sourceDeviceId'] != sourceDeviceId ||
        payload['recoveryPolicy'] != _recoveryPolicy) {
      throw const FormatException('E2EE backup context is invalid');
    }
    final backedUpMaterial = _object(
      payload['keyMaterial'],
      'E2EE backup key material',
    );
    await keyMaterialValidator.validate(backedUpMaterial);

    final freshBundle = await adapter.generateKeyBundleJson(_otkCount);
    final freshPublicBundle = _object(
      freshBundle['public_bundle'],
      'fresh E2EE public bundle',
    );
    final restoredMaterial = _cloneObject(backedUpMaterial);
    final restoredPublicBundle = _object(
      restoredMaterial['public_bundle'],
      'restored E2EE public bundle',
    );
    final freshPrivateOtks = _mapList(freshBundle['otk_pairs']);
    final freshPublicOtks = _mapList(freshPublicBundle['one_time_pre_keys']);
    final allocation = E2eeOtkAllocator.allocate(
      freshPrivatePairs: freshPrivateOtks,
      freshPublicKeys: freshPublicOtks,
      existingPrivateIds: const [],
      publishedIds: const [],
    );
    restoredMaterial['otk_pairs'] = allocation.privatePairs;
    restoredPublicBundle['one_time_pre_keys'] = allocation.publicKeys;

    final newDeviceId = metaStore.generateDeviceId();
    await api.uploadBundle({
      'deviceId': newDeviceId,
      'identityKey': restoredPublicBundle['identity_key'],
      'signingIdentityKey': restoredPublicBundle['signing_key'],
      'signedPreKey': _object(
        restoredPublicBundle['signed_pre_key'],
        'restored signed pre-key',
      )['key'],
      'signedPreKeySignature':
          restoredPublicBundle['signed_pre_key_signature'],
      'oneTimePreKeys': allocation.publicKeys,
    });

    final activeIds = activeDevices
        .map((device) => device['deviceId'])
        .whereType<String>()
        .toSet();
    final revokeIds = {sourceDeviceId, oldDeviceId}
        .where((deviceId) => deviceId != newDeviceId)
        .where(activeIds.contains)
        .toList();
    try {
      for (final deviceId in revokeIds) {
        await api.deleteDevice(deviceId);
      }
      await keyStore.saveKeyMaterial(jsonEncode(restoredMaterial));
      await keyStore.savePublicBundle(jsonEncode(restoredPublicBundle));
      await keyStore.saveDeviceId(newDeviceId);
      await sessionStore.clearAll();
      await metaStore.setPublishedOtkIds(
        newDeviceId,
        allocation.publishedIds,
      );
      await metaStore.setDeviceId(newDeviceId);
    } catch (_) {
      try {
        await api.deleteDevice(newDeviceId);
      } catch (_) {
        // The server may already have completed cleanup.
      }
      try {
        await keyStore.clearAll();
        await sessionStore.clearAll();
        await metaStore.setDeviceId(metaStore.generateDeviceId());
      } catch (_) {
        // Preserve the original recovery error without exposing key material.
      }
      rethrow;
    }

    await metaStore.clearPublishedOtkIds(oldDeviceId);
    _deviceId = newDeviceId;
    _loadedSessions.clear();
    return newDeviceId;
  }

  Future<List<Map<String, dynamic>>> listOwnDevices() async {
    await init();
    return api.getDevices(_requiredAccountId());
  }

  Future<String> getCurrentDeviceId() => ensureDeviceRegistered();

  Future<void> revokeDevice(String deviceId) async {
    await init();
    if (deviceId == _deviceId) {
      throw StateError('The current E2EE device cannot revoke itself');
    }
    await api.deleteDevice(deviceId);
  }

  String _requiredAccountId() {
    final accountId = currentUserId?.trim() ?? '';
    if (accountId.isEmpty || accountId.length > 128) {
      throw StateError('Authenticated account is required for E2EE recovery');
    }
    return accountId;
  }

  static Map<String, dynamic> _longTermBackupMaterial(
    Map<String, dynamic> material,
  ) {
    final publicBundle = _object(
      material['public_bundle'],
      'E2EE public bundle',
    );
    final signedPreKey = _object(
      publicBundle['signed_pre_key'],
      'E2EE signed pre-key',
    );
    return {
      'bridge_api_version': material['bridge_api_version'],
      'identity_key_pair_bincode': material['identity_key_pair_bincode'],
      'signing_public_key': material['signing_public_key'],
      'signing_private_key_bytes': material['signing_private_key_bytes'],
      'signed_pre_key_pair_bincode':
          material['signed_pre_key_pair_bincode'],
      'signed_pre_key_id': material['signed_pre_key_id'],
      'public_bundle': {
        'identity_key': publicBundle['identity_key'],
        'signing_key': publicBundle['signing_key'],
        'signed_pre_key': {
          'id': signedPreKey['id'],
          'key': signedPreKey['key'],
        },
        'signed_pre_key_signature':
            publicBundle['signed_pre_key_signature'],
        'one_time_pre_keys': const <Object>[],
      },
      'otk_pairs': const <Object>[],
    };
  }

  static Map<String, dynamic> _cloneObject(Map<String, dynamic> value) {
    return _object(jsonDecode(jsonEncode(value)), 'E2EE backup key material');
  }

  static Map<String, dynamic> _object(Object? value, String label) {
    if (value is! Map) throw FormatException('$label must be an object');
    return value.map((key, item) => MapEntry('$key', item));
  }

  static String _requiredString(
    Object? value,
    String label, {
    required int maxLength,
  }) {
    if (value is! String || value.trim().isEmpty || value.length > maxLength) {
      throw FormatException('Invalid E2EE backup $label');
    }
    return value;
  }

  static List<int> _decodeBase64Exact(
    Object? value,
    int expectedLength,
    String label,
  ) {
    final encoded = _requiredString(
      value,
      label,
      maxLength: expectedLength * 2,
    );
    try {
      final bytes = base64Decode(encoded);
      if (bytes.length != expectedLength) {
        throw FormatException('Invalid E2EE backup $label');
      }
      return bytes;
    } on FormatException {
      rethrow;
    } catch (_) {
      throw FormatException('Invalid E2EE backup $label');
    }
  }

  static void _expectExactKeys(
    Map<String, dynamic> value,
    Set<String> expected,
  ) {
    final actual = value.keys.toSet();
    if (actual.difference(expected).isNotEmpty ||
        expected.difference(actual).isNotEmpty) {
      throw const FormatException('E2EE backup fields are invalid');
    }
  }

  // ---------------------------------------------------------------------------
  // Negotiation -- Alice (initiator) side
  // ---------------------------------------------------------------------------

  /// Initiate E2EE negotiation with a peer.
  Future<bool> initiateNegotiation(String sessionId, String peerId) async {
    await init();

    // Clear old state.
    await _resetNegotiation(sessionId, 'negotiating');

    try {
      await api.disableEncryption(sessionId);
    } catch (_) {
      // Server may not have a session yet.
    }

    await metaStore.setSessionStatus(sessionId, 'negotiating');

    try {
      await ensureDeviceRegistered();
      final senderUserId = currentUserId?.trim() ?? '';
      if (senderUserId.isEmpty) {
        throw StateError('currentUserId is required to initiate E2EE');
      }
      final localKeys = await _getLocalKeyMaterial();
      final targetDevice = await _newestRemoteDevice(peerId);
      final remoteDeviceId = targetDevice['deviceId'] as String;
      if (remoteDeviceId.isEmpty) {
        throw Exception('remote user has no active E2EE device');
      }

      // Fetch remote bundle from server.
      final remoteBundle = await api.getBundle(
        peerId,
        deviceId: remoteDeviceId,
        conversationId: sessionId,
        requesterDeviceId: _deviceId,
      );
      final resolvedRemoteDeviceId = remoteBundle['deviceId'] as String;

      // Build PreKeyBundleFetch for FRB.
      final remoteBundleForFrb = _buildRemoteBundleJson(remoteBundle);
      final identityKeyPairBincode =
          localKeys['identity_key_pair_bincode'] as String;

      // Create outbound session via FRB.
      final outboundResult = await adapter.createOutboundSession(
        sessionId: sessionId,
        localIdentityKeyPairBase64: identityKeyPairBincode,
        remoteBundleBase64:
            base64Encode(utf8.encode(jsonEncode(remoteBundleForFrb))),
      );

      // Save session state as v3 envelope.
      final stateBase64 = outboundResult['state'] as String;
      await sessionStore.saveSession(
        sessionId: sessionId,
        stateBase64: stateBase64,
        localDeviceId: _deviceId,
        remoteUserId: peerId,
        remoteDeviceId: resolvedRemoteDeviceId,
        direction: 'outbound',
      );
      await metaStore.setRemoteDeviceId(sessionId, resolvedRemoteDeviceId);

      // Track in memory.
      _loadedSessions.add(sessionId);

      // Generate and save verify phrase.
      final verifyPhrase = _generateVerifyPhrase();
      await metaStore.setVerifyPhrase(sessionId, verifyPhrase);

      // Save pending handshake.
      final handshake = outboundResult['handshake'] as String;
      final identityKey = (localKeys['public_bundle']
          as Map<String, dynamic>)['identity_key'] as String;
      final handshakePayload = jsonEncode({
        'senderUserId': senderUserId,
        'senderIdentityKey': identityKey,
        'handshake': handshake,
        'senderDeviceId': _deviceId,
        'targetDeviceId': resolvedRemoteDeviceId,
      });
      await metaStore.setPendingHandshake(sessionId, handshakePayload);

      // Send request to server.
      final signedPreKey = (localKeys['public_bundle']
          as Map<String, dynamic>)['signed_pre_key'] as Map<String, dynamic>;
      await api.requestEncryption(
        sessionId: sessionId,
        identityKey: identityKey,
        signedPreKey: signedPreKey['key'] as String,
        requestPayloadJson: jsonEncode({
          'senderUserId': senderUserId,
          'senderIdentityKey': identityKey,
          'handshake': handshake,
          'senderDeviceId': _deviceId,
          'targetDeviceId': resolvedRemoteDeviceId,
          'verifyPhrase': verifyPhrase,
        }),
      );

      await metaStore.setSessionStatus(sessionId, 'negotiating');
      return true;
    } catch (e) {
      await metaStore.clearPendingHandshake(sessionId);
      await metaStore.setSessionStatus(sessionId, 'failed');
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // Negotiation -- Bob (responder) side
  // ---------------------------------------------------------------------------

  /// Respond to an incoming E2EE negotiation request.
  Future<bool> respondToNegotiation(
    String sessionId,
    Map<String, dynamic> requestPayload,
  ) async {
    await init();

    final senderDeviceId = _firstString(
            requestPayload, const ['senderDeviceId', 'sender_device_id']) ??
        '';
    final targetDeviceId = _firstString(
            requestPayload, const ['targetDeviceId', 'target_device_id']) ??
        '';
    final senderIdentityKey = _firstString(
          requestPayload,
          const ['senderIdentityKey', 'sender_identity_key'],
        ) ??
        '';
    final handshake = _firstString(requestPayload, const ['handshake']) ?? '';
    final senderUserId = _firstString(
          requestPayload,
          const [
            'senderUserId',
            'sender_user_id',
            'requesterId',
            'requester_id',
          ],
        ) ??
        _extractPeerId(sessionId);
    final verifyPhrase =
        _firstString(requestPayload, const ['verifyPhrase', 'verify_phrase']);

    if (senderDeviceId.isEmpty || targetDeviceId.isEmpty) {
      await metaStore.setSessionStatus(sessionId, 'failed');
      return false;
    }

    await metaStore.setSessionStatus(sessionId, 'negotiating');

    try {
      await ensureDeviceRegistered();

      if (_deviceId != targetDeviceId) {
        throw Exception('negotiation request targets a different device');
      }

      final localKeys = await _getLocalKeyMaterial();
      final identityKeyPairBincode =
          localKeys['identity_key_pair_bincode'] as String;
      final signedPreKeyPairBincode =
          localKeys['signed_pre_key_pair_bincode'] as String;

      // Find the OTK pair matching the handshake.
      final otkPairs = localKeys['otk_pairs'] as List<dynamic>;
      String? otkPairBincode;
      // Parse handshake to extract OTK ID (last 4 bytes of 40-byte handshake).
      final handshakeBytes = base64Decode(handshake);
      if (handshakeBytes.length == 40) {
        final otkId = (handshakeBytes[36] << 24) |
            (handshakeBytes[37] << 16) |
            (handshakeBytes[38] << 8) |
            handshakeBytes[39];
        if (otkId != 0xffffffff) {
          for (final otk in otkPairs) {
            if ((otk as Map<String, dynamic>)['id'] == otkId) {
              otkPairBincode = otk['key_pair_bincode'] as String;
              break;
            }
          }
        }
      }

      // Create inbound session via FRB.
      final inboundResult = await adapter.createInboundSession(
        sessionId: sessionId,
        localIdentityKeyPairBase64: identityKeyPairBincode,
        localSpkPairBase64: signedPreKeyPairBincode,
        localOtkPairBase64: otkPairBincode,
        remoteIdentityKeyBase64: senderIdentityKey,
        remoteHandshakeBase64: handshake,
      );

      final consumedOtkId = inboundResult['otk_id'] as int?;
      if (consumedOtkId != null) {
        await keyStore.markOneTimePreKeyConsumed(consumedOtkId);
      }

      // Save session state as v3 envelope.
      final stateBase64 = inboundResult['state'] as String;
      await sessionStore.saveSession(
        sessionId: sessionId,
        stateBase64: stateBase64,
        localDeviceId: _deviceId,
        remoteUserId: senderUserId,
        remoteDeviceId: senderDeviceId,
        direction: 'inbound',
      );
      await metaStore.setRemoteDeviceId(sessionId, senderDeviceId);

      // Track in memory.
      _loadedSessions.add(sessionId);

      if (verifyPhrase != null && verifyPhrase.isNotEmpty) {
        await metaStore.setVerifyPhrase(sessionId, verifyPhrase);
      }

      await metaStore.setSessionStatus(sessionId, 'encrypted');

      // Accept on server.
      final publicBundle = localKeys['public_bundle'] as Map<String, dynamic>;
      final spk = publicBundle['signed_pre_key'] as Map<String, dynamic>;
      try {
        await api.acceptEncryption(
          sessionId: sessionId,
          signedPreKey: spk['key'] as String,
        );
      } catch (_) {
        // Session is already established locally; do not fail.
      }

      return true;
    } catch (e) {
      await metaStore.setSessionStatus(sessionId, 'failed');
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // Encrypt / Decrypt
  // ---------------------------------------------------------------------------

  /// Encrypt plaintext to an E2EE envelope.
  Future<Map<String, dynamic>> encryptToEnvelope({
    required String sessionId,
    required String senderDeviceId,
    required String recipientDeviceId,
    required String plaintext,
  }) async {
    await init();

    final remoteUserId = _extractPeerId(sessionId);
    return _encryptToDeviceEnvelope(
      sessionId: sessionId,
      senderDeviceId: senderDeviceId,
      remoteUserId: remoteUserId,
      recipientDeviceId: recipientDeviceId,
      plaintext: plaintext,
    );
  }

  /// Encrypt plaintext once for every active peer device and for the sender's
  /// other active devices.
  ///
  /// Each returned item matches the backend `e2eeEnvelopes` API shape:
  /// `{recipientUserId, recipientDeviceId, envelope}`.
  Future<List<Map<String, dynamic>>> encryptToDeviceEnvelopes({
    required String sessionId,
    required String senderDeviceId,
    required String peerUserId,
    required String plaintext,
  }) async {
    await init();

    final envelopes = <Map<String, dynamic>>[];
    final seenDeviceIds = <String>{};
    var peerEnvelopeCount = 0;
    final senderUserId = currentUserId?.trim() ?? '';
    final recipientUsers = <String>[
      peerUserId,
      if (senderUserId.isNotEmpty && senderUserId != peerUserId) senderUserId,
    ];
    for (final recipientUserId in recipientUsers) {
      final devices = await api.getDevices(recipientUserId);
      devices.sort((a, b) {
        final left = DateTime.tryParse(a['lastActiveAt'] as String? ?? '')
                ?.millisecondsSinceEpoch ??
            0;
        final right = DateTime.tryParse(b['lastActiveAt'] as String? ?? '')
                ?.millisecondsSinceEpoch ??
            0;
        return right.compareTo(left);
      });

      for (final device in devices) {
        final deviceId = device['deviceId']?.toString() ?? '';
        final isCurrentSenderDevice =
            recipientUserId == senderUserId && deviceId == senderDeviceId;
        if (deviceId.isEmpty ||
            isCurrentSenderDevice ||
            !seenDeviceIds.add(deviceId)) {
          continue;
        }
        final envelope = await _encryptToDeviceEnvelope(
          sessionId: sessionId,
          senderDeviceId: senderDeviceId,
          remoteUserId: recipientUserId,
          recipientDeviceId: deviceId,
          plaintext: plaintext,
        );
        envelopes.add({
          'recipientUserId': recipientUserId,
          'recipientDeviceId': deviceId,
          'envelope': envelope,
        });
        if (recipientUserId == peerUserId) peerEnvelopeCount++;
      }
    }

    if (peerEnvelopeCount == 0) {
      throw Exception('remote user has no active E2EE device');
    }
    return envelopes;
  }

  Future<Map<String, dynamic>> _encryptToDeviceEnvelope({
    required String sessionId,
    required String senderDeviceId,
    required String remoteUserId,
    required String recipientDeviceId,
    required String plaintext,
  }) async {
    final session = await _ensureOutboundSessionForDevice(
      sessionId: sessionId,
      senderDeviceId: senderDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: recipientDeviceId,
    );

    // Encrypt via FRB.
    final plaintextBase64 = base64Encode(utf8.encode(plaintext));
    final result = await adapter.encryptMessage(
      stateBase64: session.stateBase64,
      plaintextBase64: plaintextBase64,
      senderDeviceId: senderDeviceId,
      recipientDeviceId: recipientDeviceId,
      sessionId: sessionId,
      handshakeBase64: session.handshakeBase64,
    );

    // Save updated session state as v3 envelope.
    final newStateBase64 = result['new_state'] as String;
    await sessionStore.saveSession(
      sessionId: sessionId,
      stateBase64: newStateBase64,
      localDeviceId: senderDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: recipientDeviceId,
      direction: 'outbound',
    );

    // Return envelope without new_state (internal state must not leak).
    final envelope = Map<String, dynamic>.from(result);
    envelope.remove('new_state');
    return envelope;
  }

  Future<({String stateBase64, String? handshakeBase64})>
      _ensureOutboundSessionForDevice({
    required String sessionId,
    required String senderDeviceId,
    required String remoteUserId,
    required String remoteDeviceId,
  }) async {
    final existing = await sessionStore.getSession(
      sessionId: sessionId,
      localDeviceId: senderDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: remoteDeviceId,
    );
    if (existing != null) {
      return (stateBase64: existing, handshakeBase64: null);
    }

    final localKeys = await _getLocalKeyMaterial();
    final remoteBundle = await api.getBundle(
      remoteUserId,
      deviceId: remoteDeviceId,
      conversationId: sessionId,
      requesterDeviceId: senderDeviceId,
    );
    final resolvedRemoteDeviceId = remoteBundle['deviceId'] as String;
    final remoteBundleForFrb = _buildRemoteBundleJson(remoteBundle);
    final identityKeyPairBincode =
        localKeys['identity_key_pair_bincode'] as String;

    final outboundResult = await adapter.createOutboundSession(
      sessionId: sessionId,
      localIdentityKeyPairBase64: identityKeyPairBincode,
      remoteBundleBase64:
          base64Encode(utf8.encode(jsonEncode(remoteBundleForFrb))),
    );

    final stateBase64 = outboundResult['state'] as String;
    await sessionStore.saveSession(
      sessionId: sessionId,
      stateBase64: stateBase64,
      localDeviceId: senderDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: resolvedRemoteDeviceId,
      direction: 'outbound',
    );
    final currentRemoteDeviceId = await metaStore.getRemoteDeviceId(sessionId);
    if (currentRemoteDeviceId == null || currentRemoteDeviceId.isEmpty) {
      await metaStore.setRemoteDeviceId(sessionId, resolvedRemoteDeviceId);
    }

    return (
      stateBase64: stateBase64,
      handshakeBase64: outboundResult['handshake'] as String?,
    );
  }

  /// Decrypt an E2EE envelope to plaintext.
  Future<String> decryptEnvelope({
    required String sessionId,
    required Map<String, dynamic> envelope,
  }) async {
    await init();

    final normalizedEnvelope = _normalizeEnvelopeForRust(envelope);
    final senderDeviceId = _firstString(
          normalizedEnvelope,
          const ['sender_device_id', 'senderDeviceId'],
        ) ??
        '';
    if (senderDeviceId.isEmpty) {
      throw FormatException('E2EE envelope missing sender device id');
    }
    final localDeviceId = _deviceId;
    final remoteUserId = _extractPeerId(sessionId);

    // Get stored session state.
    final stateBase64 = await sessionStore.getSession(
      sessionId: sessionId,
      localDeviceId: localDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: senderDeviceId,
    );

    if (stateBase64 == null) {
      throw Exception('no E2EE session found for $sessionId');
    }

    // Decrypt via FRB.
    final result = await adapter.decryptMessage(
      stateBase64: stateBase64,
      envelope: normalizedEnvelope,
    );

    // Save updated session state as v3 envelope.
    final newStateBase64 = result['new_state'] as String;
    await sessionStore.saveSession(
      sessionId: sessionId,
      stateBase64: newStateBase64,
      localDeviceId: localDeviceId,
      remoteUserId: remoteUserId,
      remoteDeviceId: senderDeviceId,
      direction: 'inbound',
    );

    // Track in memory.
    _loadedSessions.add(sessionId);

    // Decode plaintext.
    final plaintextBase64 = result['plaintext'] as String;
    return utf8.decode(base64Decode(plaintextBase64));
  }

  // ---------------------------------------------------------------------------
  // Exit Encryption
  // ---------------------------------------------------------------------------

  /// Delete session + clear metadata + disable on server.
  Future<void> exitEncryption(String sessionId) async {
    await init();

    await sessionStore.deleteSession(sessionId);
    await metaStore.clearSession(sessionId);
    _loadedSessions.remove(sessionId);

    try {
      await api.disableEncryption(sessionId);
    } catch (_) {
      // Server may not have a session record.
    }
  }

  /// Load server-side pending negotiation requests for the current user.
  Future<List<E2eeNegotiationEvent>> getPendingNegotiations() async {
    await init();
    return api.getPendingNegotiations();
  }

  /// Reject an incoming negotiation and clear local transient state.
  Future<void> rejectNegotiation(String sessionId) async {
    await init();

    await _resetNegotiation(sessionId, 'plaintext');

    try {
      await api.rejectEncryption(sessionId);
    } catch (_) {
      // Local state is authoritative for the UI.
    }
  }

  /// Reconcile local E2EE state with the server-side negotiation state.
  ///
  /// This recovers devices that missed websocket negotiation events while
  /// offline. It only exposes locally persisted Rust session state when the
  /// server confirms that the channel is encrypted.
  Future<String> syncSessionStatus(String sessionId) async {
    await init();

    try {
      final remote = await api.getSessionStatus(sessionId);
      final remoteStatus = remote['status']?.toString() ?? 'plaintext';

      if (remoteStatus == 'encrypted') {
        final existingRemoteDeviceId =
            await metaStore.getRemoteDeviceId(sessionId);
        if (existingRemoteDeviceId != null &&
            existingRemoteDeviceId.isNotEmpty) {
          final stateBase64 = await sessionStore.getSession(
            sessionId: sessionId,
            localDeviceId: _deviceId,
            remoteUserId: _extractPeerId(sessionId),
            remoteDeviceId: existingRemoteDeviceId,
          );
          if (stateBase64 != null) {
            await metaStore.setSessionStatus(sessionId, 'encrypted');
            _loadedSessions.add(sessionId);
            return 'encrypted';
          }
        }

        final recovered = await sessionStore.findSessionByLocalDevice(
          sessionId: sessionId,
          localDeviceId: _deviceId,
        );
        if (recovered != null && recovered.remoteDeviceId.isNotEmpty) {
          await metaStore.setRemoteDeviceId(
            sessionId,
            recovered.remoteDeviceId,
          );
          await metaStore.setSessionStatus(sessionId, 'encrypted');
          _loadedSessions.add(sessionId);
          return 'encrypted';
        }

        await metaStore.setSessionStatus(sessionId, 'failed');
        return 'failed';
      }

      if (remoteStatus == 'pending') {
        await metaStore.setSessionStatus(sessionId, 'negotiating');
        return 'negotiating';
      }

      if (remoteStatus == 'plaintext' || remoteStatus == 'rejected') {
        await sessionStore.deleteSession(sessionId);
        await metaStore.clearSession(sessionId);
        await metaStore.setSessionStatus(sessionId, 'plaintext');
        _loadedSessions.remove(sessionId);
        return 'plaintext';
      }

      await metaStore.setSessionStatus(sessionId, 'failed');
      return 'failed';
    } catch (_) {
      return metaStore.getSessionStatus(sessionId);
    }
  }

  // ---------------------------------------------------------------------------
  // Internal Helpers
  // ---------------------------------------------------------------------------

  /// Load key material JSON from local storage.
  Future<Map<String, dynamic>> _getLocalKeyMaterial() async {
    final raw = await keyStore.getKeyMaterial();
    if (raw == null) {
      throw Exception('local E2EE key material not found');
    }
    return jsonDecode(raw) as Map<String, dynamic>;
  }

  String? _firstString(Map<String, dynamic> source, Iterable<String> keys) {
    for (final key in keys) {
      final value = source[key];
      if (value == null) continue;
      final text = value is String ? value.trim() : value.toString().trim();
      if (text.isNotEmpty) return text;
    }
    return null;
  }

  Map<String, dynamic> _normalizeEnvelopeForRust(
      Map<String, dynamic> envelope) {
    final normalized = Map<String, dynamic>.from(envelope);

    void copyAlias(String target, Iterable<String> aliases) {
      if (normalized[target] != null) return;
      for (final alias in aliases) {
        final value = envelope[alias];
        if (value != null) {
          normalized[target] = value;
          return;
        }
      }
    }

    copyAlias('algorithm', const ['alg']);
    copyAlias('sender_device_id', const ['senderDeviceId']);
    copyAlias('recipient_device_id', const ['recipientDeviceId']);
    copyAlias('recipient_device_ids', const ['recipientDeviceIds']);
    copyAlias('recipient_user_id', const ['recipientUserId']);
    copyAlias('session_id', const ['sessionId']);
    copyAlias('key_version', const ['keyVersion']);
    return normalized;
  }

  /// Build the PreKeyBundleFetch JSON expected by the FRB bridge.
  Map<String, dynamic> _buildRemoteBundleJson(Map<String, dynamic> raw) {
    final identityKey = raw['identityKey'] as String;
    final signingKey = raw['signingIdentityKey'] as String;
    final spkString = raw['signedPreKey'] as String;
    final spkSignature = raw['signedPreKeySignature'] as String;
    final otkString = raw['oneTimePreKey'] as String?;
    final otkId = raw['oneTimePreKeyId'] as int?;

    return {
      'identity_key': identityKey,
      'signing_key': signingKey,
      'signed_pre_key': {'id': 1, 'key': spkString},
      'signed_pre_key_signature': spkSignature,
      'one_time_pre_key':
          (otkString != null && otkString.isNotEmpty && otkId != null)
              ? {'id': otkId, 'key': otkString}
              : null,
    };
  }

  Future<Map<String, dynamic>> _newestRemoteDevice(String userId) async {
    final devices = await api.getDevices(userId);
    devices.sort((a, b) {
      final left = DateTime.tryParse(a['lastActiveAt'] as String)
              ?.millisecondsSinceEpoch ??
          0;
      final right = DateTime.tryParse(b['lastActiveAt'] as String)
              ?.millisecondsSinceEpoch ??
          0;
      return right.compareTo(left);
    });
    if (devices.isEmpty || (devices.first['deviceId'] as String).isEmpty) {
      throw Exception('remote user has no active E2EE device');
    }
    return devices.first;
  }

  /// Reset negotiation state for a session.
  Future<void> _resetNegotiation(
    String sessionId, [
    String status = 'plaintext',
  ]) async {
    await metaStore.clearPendingHandshake(sessionId);
    await sessionStore.deleteSession(sessionId);
    await metaStore.setSessionStatus(sessionId, status);
    _loadedSessions.remove(sessionId);
  }

  /// Extract the peer user ID from a session ID.
  ///
  /// Supported private session ID formats:
  /// - `{userId}_private_{targetId}`
  /// - `p_{id_a}_{id_b}`
  String _extractPeerId(String sessionId) {
    final parts = sessionId.startsWith('p_')
        ? sessionId.substring(2).split('_')
        : sessionId.split('_private_');
    if (parts.length == 2) {
      if (currentUserId == null) {
        throw StateError('currentUserId is null, cannot determine peer');
      }
      return parts[0] == currentUserId ? parts[1] : parts[0];
    }
    throw FormatException('invalid E2EE private session id', sessionId);
  }

  /// Generate a 6-digit verify phrase.
  String _generateVerifyPhrase() {
    final rng = Random.secure();
    return (rng.nextInt(1000000)).toString().padLeft(6, '0');
  }
}
