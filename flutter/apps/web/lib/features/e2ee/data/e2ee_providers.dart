import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:im_core_flutter/im_core_flutter.dart';
import 'package:im_shared_features/auth.dart';
import 'package:im_shared_features/e2ee.dart' as shared;
import 'e2ee_key_store.dart' as web_key_store;
import 'e2ee_sent_message_cache.dart';
import 'e2ee_sent_message_cache_impl.dart';
import 'e2ee_session_store.dart' as web_session_store;

export 'package:im_shared_features/e2ee.dart'
    show
        E2eeApi,
        E2eeKeyStore,
        E2eeManager,
        E2eeMetaStore,
        E2eeSessionStore,
        e2eeAdapterProvider,
        e2eeApiProvider,
        e2eeKeyStoreProvider,
        e2eeManagerProvider,
        e2eeMetaStoreProvider,
        e2eeSessionStatusProvider,
        e2eeSessionStoreProvider;

final webE2eeKeyStoreProvider = Provider<shared.E2eeKeyStore>((ref) {
  final accountId = ref.watch(currentUserIdProvider);
  if (accountId == null || accountId.isEmpty) {
    throw StateError('Web E2EE key vault requires an authenticated account');
  }
  final store = web_key_store.E2eeKeyStore(
    accountId: accountId,
    storage: ref.watch(secureStorageProvider),
  );
  ref.onDispose(() => store.dispose());
  return store;
});

final webE2eeSessionStoreProvider = Provider<shared.E2eeSessionStore>((ref) {
  final accountId = ref.watch(currentUserIdProvider);
  if (accountId == null || accountId.isEmpty) {
    throw StateError(
      'Web E2EE session vault requires an authenticated account',
    );
  }
  final store = web_session_store.E2eeSessionStore(
    accountId: accountId,
    storage: ref.watch(secureStorageProvider),
  );
  ref.onDispose(() => store.dispose());
  return store;
});

final webE2eeMetaStoreProvider = Provider<shared.E2eeMetaStore>((ref) {
  final accountId = ref.watch(currentUserIdProvider);
  if (accountId == null || accountId.isEmpty) {
    throw StateError('Web E2EE metadata requires an authenticated account');
  }
  return shared.E2eeMetaStore(
    ref.watch(secureStorageProvider),
    namespace: sha256.convert(utf8.encode(accountId)).toString(),
  );
});

final e2eeSentMessageCacheProvider = Provider<E2eeSentMessageCache>((ref) {
  final accountId = ref.watch(currentUserIdProvider);
  if (accountId == null || accountId.isEmpty) {
    throw StateError(
      'Web E2EE sent cache requires an authenticated account',
    );
  }
  final storage = SecureSentMessageCacheStorage(
    accountId: accountId,
    storage: ref.watch(secureStorageProvider),
  );
  return E2eeSentMessageCache(storage: storage);
});
