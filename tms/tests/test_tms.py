# Copyright 2019 Alexandre Díaz
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
from psycopg2 import IntegrityError

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import Form
from odoo.tools import mute_logger

from .common import TestTMS


class TestTMSFlow(TestTMS):
    def test_sale_order_creation(self):
        # Create Product
        product = self.env["product.product"].create(
            {
                "product_tmpl_id": self.delivered_product_tmpl.id,
            }
        )

        # Create Package
        package = self.env["tms.package"].create(
            {
                "shipping_origin_id": self.partner_origin.id,
                "shipping_destination_id": self.partner_destination.id,
                "pickup_date": fields.Datetime.now(),
                "partner_id": self.customer.id,
            }
        )
        # Create Sale Order
        sale_order = self.env["sale.order"].create(
            {
                "partner_id": self.customer.id,
                "wagon": "TestWagon",
                "vessel": "TestVessel",
                "order_line": [
                    (
                        0,
                        False,
                        {
                            "product_id": product.id,
                            "pickup_date": fields.Datetime.now(),
                            "shipping_origin_id": self.partner_origin.id,
                            "shipping_destination_id": self.partner_destination.id,
                            "tms_package_ids": [(6, False, [package.id])],
                            "equipment_id": self.equipment.id,
                        },
                    )
                ],
            }
        )

        sale_order.action_confirm()
        sale_order._compute_tasks_ids()
        self.assertEqual(sale_order.tasks_count, 1)
        self.assertTrue(sale_order.tasks_ids)

        # Verify task
        task = sale_order.tasks_ids[0]
        self.assertTrue(task)
        self.assertEqual(len(task.tms_package_ids), 1)
        self.assertEqual(task.wagon, "TestWagon")
        self.assertEqual(task.vessel, "TestVessel")
        # Update Task
        task.write(
            {
                "driver_id": self.driver.id,
                "tractor_id": self.vehicle.id,
            }
        )
        self.assertEqual(self.vehicle.task_count, 1)

        # Update Sale Order
        sale_order.write({"wagon": "TextWagonB", "vessel": "TestVesselB"})
        self.assertNotEqual(task.wagon, "TextWagon")
        self.assertNotEqual(task.vessel, "TestVessel")

    def test_vehicle_create_and_edit_from_many2one(self):
        # "Create and edit..." from a vehicle many2one sends the typed text
        # as default_name, which is a computed field on fleet.vehicle
        vehicle_form = Form(
            self.env["fleet.vehicle"].with_context(
                default_vehicle_type="tractor", default_name="1234-ABC"
            )
        )
        self.assertEqual(vehicle_form.license_plate, "1234-ABC")
        vehicle_form.model_id = self.vehicle_model
        vehicle = vehicle_form.save()
        self.assertEqual(vehicle.license_plate, "1234-ABC")

    def test_vehicle_quick_create_from_many2one(self):
        # "Create" from a vehicle many2one calls name_create with the typed text
        self.env["ir.default"].set("fleet.vehicle", "model_id", self.vehicle_model.id)
        vehicle_id, display_name = (
            self.env["fleet.vehicle"]
            .with_context(default_vehicle_type="tractor")
            .name_create("1234-ABC")
        )
        vehicle = self.env["fleet.vehicle"].browse(vehicle_id)
        self.assertEqual(vehicle.license_plate, "1234-ABC")
        self.assertEqual(vehicle.model_id, self.vehicle_model)
        self.assertEqual(display_name, vehicle.display_name)

    def test_vehicle_quick_create_default_model_by_type(self):
        trailer_model = self.env["fleet.vehicle.model"].create(
            {
                "name": "Test Trailer Model",
                "brand_id": self.vehicle_model_brand.id,
                "vehicle_type": "trailer",
            }
        )
        IrDefault = self.env["ir.default"]
        IrDefault.set("fleet.vehicle", "model_id", self.vehicle_model.id)
        Vehicle = self.env["fleet.vehicle"]
        # The generic default model is a tractor, so it is not used for a trailer
        with (
            self.assertRaises(IntegrityError),
            mute_logger("odoo.sql_db"),
            self.cr.savepoint(),
        ):
            Vehicle.with_context(default_vehicle_type="trailer").name_create("T-1")
        IrDefault.set(
            "fleet.vehicle",
            "model_id",
            trailer_model.id,
            condition="vehicle_type=trailer",
        )
        trailer_id = Vehicle.with_context(default_vehicle_type="trailer").name_create(
            "T-1"
        )[0]
        trailer = Vehicle.browse(trailer_id)
        self.assertEqual(trailer.model_id, trailer_model)
        self.assertEqual(trailer.vehicle_type, "trailer")
        tractor_id = Vehicle.with_context(default_vehicle_type="tractor").name_create(
            "T-2"
        )[0]
        self.assertEqual(Vehicle.browse(tractor_id).model_id, self.vehicle_model)

    def _create_level_order(self, *products):
        sale_order = self.env["sale.order"].create(
            {
                "partner_id": self.customer.id,
                "order_line": [
                    Command.create({"product_id": product.id, "sequence": sequence})
                    for sequence, product in enumerate(products)
                ],
            }
        )
        sale_order.action_confirm()
        return sale_order.order_line

    def test_subtask_parent_skips_lines_without_task(self):
        main_line, extra_line = self._create_level_order(
            self.ordered_product_tmpl.product_variant_id,
            self.surcharge_product,
            self.extra_product,
        )[::2]
        self.assertEqual(extra_line.parent_line_id, main_line)
        self.assertEqual(extra_line.task_id.parent_id, main_line.task_id)
        self.assertEqual(extra_line.task_id.project_id, main_line.task_id.project_id)

    def test_subtask_without_parent_task_keeps_order_project(self):
        # Global project tasks are generated after the task_in_project ones
        self.ordered_product_tmpl.write(
            {"service_tracking": "task_global_project", "project_id": self.project.id}
        )
        main_line, extra_line = self._create_level_order(
            self.ordered_product_tmpl.product_variant_id, self.extra_product
        )
        self.assertEqual(extra_line.parent_line_id, main_line)
        self.assertFalse(extra_line.task_id.parent_id)
        self.assertTrue(extra_line.task_id.project_id)
        self.assertEqual(extra_line.task_id.project_id, extra_line.project_id)

    def test_task_state_from_folded_stage(self):
        Stage = self.env["project.task.type"]
        open_stage = Stage.create(
            {"name": "Open", "sequence": 1, "project_ids": [(4, self.project.id)]}
        )
        closed_stage = Stage.create(
            {
                "name": "Closed",
                "sequence": 2,
                "fold": True,
                "project_ids": [(4, self.project.id)],
            }
        )
        task = self.env["project.task"].create(
            {"name": "Test task", "project_id": self.project.id}
        )
        task.stage_id = open_stage
        self.assertEqual(task.state, "01_in_progress")
        task.stage_id = closed_stage
        self.assertEqual(task.state, "1_done")
        self.assertEqual(task.progress_status, "closed")
        task.stage_id = open_stage
        self.assertEqual(task.state, "01_in_progress")
        self.assertNotEqual(task.progress_status, "closed")
        # A cancelled task keeps its state in a folded stage
        task.state = "1_canceled"
        task.stage_id = closed_stage
        self.assertEqual(task.state, "1_canceled")

    def test_planning_kanban_tractor_groups(self):
        SaleType = self.env["sale.order.type"]
        sale_type = SaleType.create({"name": "Road"})
        other_sale_type = SaleType.create({"name": "Containers"})
        self.vehicle.write(
            {"always_show_in_kanban": True, "sale_type_ids": [(6, 0, sale_type.ids)]}
        )
        other_tractor = self.vehicle.copy(
            {
                "license_plate": "Test-Vehicle-2",
                "always_show_in_kanban": True,
                "sale_type_ids": [(6, 0, other_sale_type.ids)],
            }
        )
        Task = self.env["project.task"].with_context(tms_show_all_kanban_vehicles=True)
        domain = [("display_in_project", "=", True)]

        def tractor_groups(task_model, domain):
            groups = task_model.web_read_group(domain, ["tractor_id"], ["tractor_id"])
            return {
                group["tractor_id"] and group["tractor_id"][0]
                for group in groups["groups"]
            }

        tractors = tractor_groups(Task, domain)
        self.assertIn(self.vehicle.id, tractors)
        self.assertIn(other_tractor.id, tractors)
        # The sale type filter of the tasks also applies to the vehicles
        tractors = tractor_groups(
            Task.with_context(pass_task2vehicle_filter=True),
            ["&", *domain, ("sale_type_id", "=", sale_type.id)],
        )
        self.assertIn(self.vehicle.id, tractors)
        self.assertNotIn(other_tractor.id, tractors)

    def test_estimate_route_without_key(self):
        self.env["ir.config_parameter"].sudo().set_param(
            "base_geolocalize.google_map_api_key", False
        )
        self.env.company.openrouteservice_api_key = False
        task = self.env["project.task"].create(
            {"name": "Route task", "project_id": self.project.id}
        )
        with self.assertRaises(UserError):
            task.get_route_info()

    def test_personal_stage_linked_to_project(self):
        personal_stage = self.env["project.task.type"].create(
            {"name": "Personal stage", "user_id": self.env.user.id}
        )
        shared_stage = self.env["project.task.type"].create({"name": "Shared stage"})
        self.project.type_ids = [(4, personal_stage.id), (4, shared_stage.id)]
        self.assertFalse(personal_stage.user_id)
        other_personal_stage = self.env["project.task.type"].create(
            {"name": "Other personal stage", "user_id": self.env.user.id}
        )
        self.assertEqual(other_personal_stage.user_id, self.env.user)
