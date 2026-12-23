"""Tests for the static brand camera provider registry."""

import unittest

from myVision.brand_camera.errors import UnknownProviderError
from myVision.brand_camera.registry import (
    BrandCapability,
    CapabilityNotDeclaredError,
    CredentialKind,
    DiscoveryScope,
    InterfaceSource,
    credential_field_names,
    credential_fields,
    get_provider,
    known_provider_ids,
    list_providers,
    provider_capabilities,
    provider_constraints,
    require_capability,
    require_provider,
    supports,
    unsupported_capability_reason,
)


class TestBrandProviderRegistry(unittest.TestCase):
    def test_identifiers_are_unique(self):
        ids = known_provider_ids()

        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("reolink", ids)

    def test_list_providers_matches_known_ids(self):
        self.assertEqual(
            tuple(provider.id for provider in list_providers()),
            known_provider_ids(),
        )

    def test_every_provider_declares_complete_metadata(self):
        for provider in list_providers():
            with self.subTest(provider=provider.id):
                self.assertTrue(provider.id)
                self.assertTrue(provider.display_name)
                self.assertIsInstance(provider.capabilities, frozenset)
                self.assertTrue(provider.capabilities)
                self.assertIsInstance(provider.discovery_scope, DiscoveryScope)
                self.assertTrue(provider.credential_fields)

                for field in provider.credential_fields:
                    self.assertTrue(field.name)
                    self.assertTrue(field.title)
                    self.assertTrue(field.description)
                    self.assertIsInstance(field.kind, CredentialKind)
                    self.assertIsInstance(field.required, bool)

                self.assertIsInstance(
                    provider.interface.source,
                    (InterfaceSource,),
                )
                self.assertTrue(provider.interface.documentation)
                self.assertTrue(provider.interface.endpoints)

                constraints = provider.constraints
                self.assertTrue(constraints.supported_models)
                self.assertTrue(constraints.required_firmware)
                self.assertTrue(constraints.network_requirements)
                self.assertTrue(constraints.known_limitations)

    def test_credential_field_names_are_unique_per_provider(self):
        for provider in list_providers():
            names = credential_field_names(provider.id)

            with self.subTest(provider=provider.id):
                self.assertEqual(len(names), len(set(names)))
                self.assertEqual(
                    set(names),
                    {field.name for field in provider.credential_fields},
                )

    def test_capability_queries(self):
        self.assertTrue(supports("reolink", BrandCapability.discovery))
        self.assertTrue(supports("reolink", BrandCapability.live_stream))
        self.assertFalse(supports("reolink", BrandCapability.event_clips))

        self.assertEqual(
            provider_capabilities("reolink"),
            frozenset({BrandCapability.discovery, BrandCapability.live_stream}),
        )

    def test_unsupported_capability_reports_a_readable_reason(self):
        reason = unsupported_capability_reason("reolink", BrandCapability.event_clips)

        self.assertIsNotNone(reason)
        self.assertIn("Reolink", reason)
        self.assertIn("event clips", reason)
        self.assertIsNone(
            unsupported_capability_reason("reolink", BrandCapability.discovery)
        )

        with self.assertRaises(CapabilityNotDeclaredError) as raised:
            require_capability("reolink", BrandCapability.event_clips)

        self.assertIn("Reolink", str(raised.exception))

        require_capability("reolink", BrandCapability.live_stream)

    def test_constraints_are_readable(self):
        constraints = provider_constraints("reolink")

        self.assertTrue(constraints.supported_models)
        self.assertTrue(constraints.required_firmware)
        self.assertTrue(constraints.network_requirements)
        self.assertTrue(constraints.capability_gaps)
        self.assertTrue(constraints.known_limitations)
        self.assertIsNone(constraints.stream_source_ttl_seconds)

    def test_unknown_provider(self):
        self.assertIsNone(get_provider("not-a-brand"))

        for call in (
            lambda: require_provider("not-a-brand"),
            lambda: provider_capabilities("not-a-brand"),
            lambda: provider_constraints("not-a-brand"),
            lambda: credential_fields("not-a-brand"),
            lambda: supports("not-a-brand", BrandCapability.discovery),
            lambda: unsupported_capability_reason(
                "not-a-brand", BrandCapability.discovery
            ),
            lambda: require_capability("not-a-brand", BrandCapability.discovery),
        ):
            with self.assertRaises(UnknownProviderError):
                call()

    def test_credential_field_names_tolerate_unvalidated_values(self):
        self.assertEqual(credential_field_names("not-a-brand"), ())
        self.assertEqual(credential_field_names(None), ())
        self.assertEqual(credential_field_names(42), ())

    def test_reolink_declares_the_documented_local_interface(self):
        provider = require_provider("reolink")

        self.assertEqual(provider.discovery_scope, DiscoveryScope.lan)
        self.assertEqual(
            provider.interface.source,
            InterfaceSource.vendor_documented_local_interface,
        )
        self.assertTrue(
            any(
                "cgi-bin/api.cgi" in endpoint
                for endpoint in provider.interface.endpoints
            )
        )
        self.assertIn("host", credential_field_names("reolink"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
