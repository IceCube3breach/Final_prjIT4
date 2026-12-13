from pathlib import Path
import sqlite3
import uuid
import pandas as pd
import streamlit as st


def _ensure_image_column(get_conn):
    for sql in (
        "ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN is_deleted INTEGER DEFAULT 0",
    ):
        with get_conn() as conn:
            try:
                conn.execute(sql)
            except sqlite3.OperationalError:
                pass


def _save_uploaded_image(uploaded_file, link_text):
    final_img = link_text.strip()
    if uploaded_file is not None:
        img_dir = Path("static/products")
        img_dir.mkdir(parents=True, exist_ok=True)
        save_path = img_dir / f"{uuid.uuid4().hex}{Path(uploaded_file.name).suffix}"
        save_path.write_bytes(uploaded_file.getbuffer())
        final_img = str(save_path)
    return final_img


def _flash(message):
    """Keep the success message visible after the page refreshes."""
    st.session_state["menu_flash"] = message
    st.rerun()


def _delete_product(get_conn, product_id):
    """Always removable. Products with past orders are hidden so records stay intact."""
    with get_conn() as conn:
        sold = conn.execute("SELECT 1 FROM order_items WHERE product_id=? LIMIT 1", (product_id,)).fetchone()
        conn.execute("DELETE FROM recipe_items WHERE product_id=?", (product_id,))
        if sold:
            conn.execute(
                """UPDATE products SET is_deleted=1, availability='Unavailable',
                   product_name=product_name || ' (deleted #' || product_id || ')'
                   WHERE product_id=?""",
                (product_id,),
            )
        else:
            conn.execute("DELETE FROM products WHERE product_id=?", (product_id,))


def _render_sales_management_panel(current_user_id, get_conn, log_activity):
    """Top-level Sales Management panel with 2-step verification for delete & reset."""
    with st.container(border=True):
        st.subheader("🧾 Past Sales & Reset")

        with get_conn() as conn:
            order_cols = {row["name"] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
            date_col = next((c for c in ("created_at", "order_date", "timestamp") if c in order_cols), None)
            select_date = f", {date_col} AS order_time" if date_col else ", '' AS order_time"

            sales_rows = conn.execute(
                f"""
                SELECT order_id, total_amount, payment_method, status{select_date}
                FROM orders
                ORDER BY order_id DESC
                """
            ).fetchall()

        if not sales_rows:
            st.info("No past sales recorded.")
            return

        total_sales_val = sum(float(s["total_amount"] or 0.0) for s in sales_rows)
        m1, m2 = st.columns(2)
        m1.metric("Recorded Orders", len(sales_rows))
        m2.metric("Total Recorded Sales", f"₱{total_sales_val:,.2f}")

        st.divider()
        col_del, col_reset = st.columns(2, gap="large")

        # ----------------------------------------------------------------------
        # ACTION A: DELETE INDIVIDUAL PAST SALE (2-STEP VERIFICATION)
        # ----------------------------------------------------------------------
        with col_del:
            st.markdown("**Delete a Past Sale**")
            sale_options = {}
            for sr in sales_rows:
                time_part = f" · {sr['order_time']}" if sr["order_time"] else ""
                label = f"Order #{sr['order_id']} — ₱{float(sr['total_amount'] or 0):,.2f} ({sr['payment_method']}{time_part})"
                sale_options[label] = dict(sr)

            selected_sale_label = st.selectbox(
                "Select order to delete",
                list(sale_options.keys()),
                key="select_sale_to_delete",
            )
            chosen_sale = sale_options[selected_sale_label]

            st.session_state.setdefault("pending_delete_order_id", None)

            # Step 1: Initiate delete
            if st.session_state["pending_delete_order_id"] != chosen_sale["order_id"]:
                if st.button("🗑️ Step 1: Prepare to Delete Order", key="step1_del_sale", use_container_width=True):
                    st.session_state["pending_delete_order_id"] = chosen_sale["order_id"]
                    st.rerun()
            else:
                # Step 2: 2-Step Verification Gate
                st.warning(
                    f"**Step 2 Verification:** You are about to permanently delete **Order #{chosen_sale['order_id']}** "
                    f"(₱{float(chosen_sale['total_amount'] or 0):,.2f})."
                )
                step2_check = st.checkbox(
                    f"Yes, permanently delete Order #{chosen_sale['order_id']}",
                    key=f"chk_del_sale_{chosen_sale['order_id']}",
                )
                step2_code = st.text_input(
                    "Type DELETE to confirm",
                    key=f"txt_del_sale_{chosen_sale['order_id']}",
                    placeholder="DELETE",
                )

                c_confirm, c_cancel = st.columns(2)
                can_confirm_del = step2_check and step2_code.strip().upper() == "DELETE"
                if c_confirm.button(
                    "Confirm & Delete Order",
                    type="primary",
                    disabled=not can_confirm_del,
                    key=f"btn_confirm_del_{chosen_sale['order_id']}",
                    use_container_width=True,
                ):
                    with get_conn() as conn:
                        conn.execute("DELETE FROM order_items WHERE order_id=?", (chosen_sale["order_id"],))
                        conn.execute("DELETE FROM orders WHERE order_id=?", (chosen_sale["order_id"],))
                    log_activity(current_user_id, "Deleted Sale", f"Order #{chosen_sale['order_id']}")
                    st.session_state["pending_delete_order_id"] = None
                    _flash(f"Order #{chosen_sale['order_id']} has been deleted.")

                if c_cancel.button("Cancel", key=f"btn_cancel_del_{chosen_sale['order_id']}", use_container_width=True):
                    st.session_state["pending_delete_order_id"] = None
                    st.rerun()

        # ----------------------------------------------------------------------
        # ACTION B: RESET ALL SALES (2-STEP VERIFICATION)
        # ----------------------------------------------------------------------
        with col_reset:
            st.markdown("**Reset All Sales**")
            st.caption("Permanently clears all orders and sales history from the database.")

            st.session_state.setdefault("pending_reset_all_sales", False)

            # Step 1: Initiate reset
            if not st.session_state["pending_reset_all_sales"]:
                if st.button("⚠️ Step 1: Initiate Sales Reset", key="step1_reset_sales", use_container_width=True):
                    st.session_state["pending_reset_all_sales"] = True
                    st.rerun()
            else:
                # Step 2: 2-Step Verification Gate
                st.error(
                    f"**Step 2 Verification:** This will erase all **{len(sales_rows)}** recorded orders "
                    f"(totaling **₱{total_sales_val:,.2f}**). This action cannot be undone."
                )
                reset_check = st.checkbox(
                    "I understand that all sales records will be permanently erased.",
                    key="chk_reset_all_sales",
                )
                reset_phrase = st.text_input(
                    "Type RESET ALL SALES to confirm",
                    key="txt_reset_all_sales",
                    placeholder="RESET ALL SALES",
                )

                r_confirm, r_cancel = st.columns(2)
                can_confirm_reset = reset_check and reset_phrase.strip().upper() == "RESET ALL SALES"
                if r_confirm.button(
                    "Confirm & Reset All Sales",
                    type="primary",
                    disabled=not can_confirm_reset,
                    key="btn_confirm_reset_all",
                    use_container_width=True,
                ):
                    with get_conn() as conn:
                        conn.execute("DELETE FROM order_items")
                        conn.execute("DELETE FROM orders")
                        # Restart the order ID at 1
                        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
                            conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('orders','order_items')")
                    log_activity(current_user_id, "Reset Sales", "Deleted all past sales records")
                    st.session_state["pending_reset_all_sales"] = False
                    st.session_state["pending_delete_order_id"] = None
                    _flash("All past sales have been reset.")

                if r_cancel.button("Cancel", key="btn_cancel_reset_all", use_container_width=True):
                    st.session_state["pending_reset_all_sales"] = False
                    st.rerun()


def render_menu_tab(current_user_id, get_conn, log_activity):
    _ensure_image_column(get_conn)
    if "menu_flash" in st.session_state:
        st.success(st.session_state.pop("menu_flash"))

    # TOP: PAST SALES & RESET
    _render_sales_management_panel(current_user_id, get_conn, log_activity)

    left, right = st.columns(2)

    # ==========================================================================
    # LEFT COLUMN: ADD / REMOVE CATEGORY & ADD PRODUCT (WITH PHOTO)
    # ==========================================================================
    with left.container(border=True):
        st.subheader("Add Category")
        cat = st.text_input("Category name", key="new_category_name")
        desc = st.text_input("Category description", key="new_category_desc")
        if st.button("Save Category", type="primary"):
            if not cat.strip():
                st.warning("Enter a category name first.")
            else:
                try:
                    with get_conn() as conn:
                        conn.execute(
                            "INSERT INTO categories(category_name,description) VALUES(?,?)",
                            (cat.strip(), desc.strip()),
                        )
                    log_activity(current_user_id, "Added Category", cat.strip())
                    _flash("Category saved.")
                except sqlite3.IntegrityError:
                    st.error("That category already exists.")

        # --- REMOVE CATEGORY WITH 🗑️ ICON ---
        with get_conn() as conn:
            cat_rows = conn.execute(
                """
                SELECT c.category_id, c.category_name, COUNT(p.product_id) AS item_count
                FROM categories c
                LEFT JOIN products p ON c.category_id = p.category_id AND p.is_deleted = 0
                WHERE c.category_name <> 'Archived'
                GROUP BY c.category_id, c.category_name
                ORDER BY c.category_name
                """
            ).fetchall()

        if cat_rows:
            with st.expander("🗑️ Remove Category", expanded=False):
                for cr in cat_rows:
                    c_name, c_del = st.columns([4, 1], vertical_alignment="center")
                    c_name.write(f'**{cr["category_name"]}** ({cr["item_count"]} items)')
                    if c_del.button("🗑️", key=f"del_cat_{cr['category_id']}", help=f"Remove {cr['category_name']}"):
                        if cr["item_count"] > 0:
                            st.error(f'Cannot remove **{cr["category_name"]}** while it still has products.')
                        else:
                            with get_conn() as conn:
                                # Move hidden (deleted but sold) products out of the way
                                if conn.execute("SELECT 1 FROM products WHERE category_id=?", (cr["category_id"],)).fetchone():
                                    conn.execute("INSERT OR IGNORE INTO categories(category_name,description) VALUES('Archived','')")
                                    conn.execute(
                                        """UPDATE products SET category_id=(SELECT category_id FROM categories
                                           WHERE category_name='Archived') WHERE category_id=?""",
                                        (cr["category_id"],),
                                    )
                                conn.execute("DELETE FROM categories WHERE category_id=?", (cr["category_id"],))
                            log_activity(current_user_id, "Removed Category", cr["category_name"])
                            _flash(f'Removed category **{cr["category_name"]}**.')

        st.divider()
        st.subheader("Add Product")
        with get_conn() as conn:
            cats = conn.execute(
                "SELECT category_id,category_name FROM categories WHERE category_name<>'Archived' ORDER BY category_name"
            ).fetchall()
            stock = conn.execute(
                "SELECT ingredient_id,ingredient_name,unit FROM ingredients ORDER BY ingredient_name"
            ).fetchall()
        cmap = {r["category_name"]: r["category_id"] for r in cats}
        imap = {f'{r["ingredient_name"]} ({r["unit"]})': r["ingredient_id"] for r in stock}

        if cmap and imap:
            v = st.session_state.get("add_form_version", 0)  # changes to clear the form
            category = st.selectbox("Category", list(cmap), key=f"new_cat_{v}")
            name = st.text_input("Product name", key=f"new_name_{v}")
            detail = st.text_area("Short description", key=f"new_desc_{v}", height=75)
            price = st.number_input("Selling price (₱)", min_value=0.0, value=100.0, step=5.0, key=f"new_price_{v}")
            status = st.selectbox("Availability", ["Available", "Unavailable"], key=f"new_status_{v}")

            st.markdown("**Ingredients (required)**")
            table = st.data_editor(
                pd.DataFrame({"Ingredient": pd.Series(dtype="object"), "Quantity": pd.Series(dtype="float")}),
                key=f"new_recipe_{v}",
                num_rows="dynamic",
                hide_index=True,
                use_container_width=True,
                column_config={
                    "Ingredient": st.column_config.SelectboxColumn(options=list(imap), required=True),
                    "Quantity": st.column_config.NumberColumn("Quantity per serving", min_value=0.01, required=True),
                },
            )
            recipe = {
                imap[row["Ingredient"]]: float(row["Quantity"])
                for _, row in table.iterrows()
                if row["Ingredient"] in imap and pd.notna(row["Quantity"])
            }

            # Optional image upload or link for new product
            img_file = st.file_uploader(
                "Upload product photo (optional)",
                type=["png", "jpg", "jpeg", "webp"],
                key=f"new_prod_file_{v}",
            )
            img_link = st.text_input("Or paste image URL", placeholder="https://...", key=f"new_prod_url_{v}")

            if st.button("Add Product", type="primary"):
                if not name.strip():
                    st.warning("Enter a product name.")
                elif not recipe:
                    st.warning("List at least one ingredient and its quantity.")
                else:
                    final_img = _save_uploaded_image(img_file, img_link)
                    try:
                        with get_conn() as conn:
                            new_id = conn.execute(
                                """INSERT INTO products(category_id,product_name,description,price,availability,image_url)
                                   VALUES(?,?,?,?,?,?)""",
                                (cmap[category], name.strip(), detail.strip(), price, status, final_img),
                            ).lastrowid
                            conn.executemany(
                                "INSERT INTO recipe_items(product_id,ingredient_id,quantity_used) VALUES(?,?,?)",
                                [(new_id, i, q) for i, q in recipe.items()],
                            )
                        log_activity(current_user_id, "Added Product", name.strip())
                        st.session_state["add_form_version"] = v + 1
                        _flash("Product added.")
                    except sqlite3.IntegrityError as e:
                        st.error(f"Could not add the product: {e}")
        else:
            st.info("Add a category and at least one ingredient before adding products.")

    # ==========================================================================
    # RIGHT COLUMN: RECIPES, AVAILABILITY/REMOVAL & UPDATE EXISTING PHOTO
    # ==========================================================================
    with right.container(border=True):
        st.subheader("Link Recipe Ingredients")
        with get_conn() as conn:
            products = conn.execute(
                "SELECT product_id,product_name FROM products WHERE is_deleted=0 ORDER BY product_name"
            ).fetchall()

        if products and imap:
            pmap = {r["product_name"]: r["product_id"] for r in products}
            product = st.selectbox("Product for recipe", list(pmap))
            ingredient = st.selectbox("Ingredient", list(imap))
            amount = st.number_input("Quantity used per serving", min_value=0.01, value=1.0, step=0.5)

            if st.button("Save Recipe Ingredient"):
                with get_conn() as conn:
                    conn.execute(
                        """INSERT INTO recipe_items(product_id,ingredient_id,quantity_used)
                           VALUES(?,?,?) ON CONFLICT(product_id,ingredient_id)
                           DO UPDATE SET quantity_used=excluded.quantity_used""",
                        (pmap[product], imap[ingredient], amount),
                    )
                log_activity(current_user_id, "Updated Recipe", f"{product}: {ingredient} {amount}")
                _flash("Recipe saved.")

            # --- REMOVE LINKED RECIPE INGREDIENT WITH 🗑️ ICON ---
            with get_conn() as conn:
                linked = conn.execute(
                    """
                    SELECT ri.ingredient_id, i.ingredient_name, ri.quantity_used, i.unit
                    FROM recipe_items ri
                    JOIN ingredients i ON i.ingredient_id = ri.ingredient_id
                    WHERE ri.product_id = ?
                    ORDER BY i.ingredient_name
                    """,
                    (pmap[product],),
                ).fetchall()

            if linked:
                with st.expander(f"🗑️ Manage {product} Recipe ({len(linked)})", expanded=False):
                    for lr in linked:
                        r_lbl, r_del = st.columns([4, 1], vertical_alignment="center")
                        r_lbl.caption(f'{lr["ingredient_name"]} — {lr["quantity_used"]} {lr["unit"]}')
                        if r_del.button(
                            "🗑️",
                            key=f"del_ri_{pmap[product]}_{lr['ingredient_id']}",
                            help=f"Remove {lr['ingredient_name']} from {product}",
                        ):
                            with get_conn() as conn:
                                conn.execute(
                                    "DELETE FROM recipe_items WHERE product_id=? AND ingredient_id=?",
                                    (pmap[product], lr["ingredient_id"]),
                                )
                            log_activity(current_user_id, "Removed Recipe Ingredient", f"{product}: {lr['ingredient_name']}")
                            st.rerun()
        else:
            st.info("Add at least one product and one ingredient first.")

        st.divider()
        st.subheader("Product Availability & Removal")
        with get_conn() as conn:
            rows = conn.execute(
                """SELECT p.product_id,p.product_name,c.category_name,p.category_id,p.description,
                          p.price,p.availability
                   FROM products p JOIN categories c ON c.category_id=p.category_id
                   WHERE p.is_deleted=0
                   ORDER BY p.product_name"""
            ).fetchall()

        if rows:
            for r in rows:
                a, b, c, d = st.columns([2.6, 1.4, 1.3, 0.7], vertical_alignment="center")
                a.write(f'**{r["product_name"]}** · {r["category_name"]}')
                b.caption(f'₱{r["price"]:,.2f} · {r["availability"]}')
                new = "Unavailable" if r["availability"] == "Available" else "Available"

                if c.button("Set " + new, key=f"availability_{r['product_id']}"):
                    with get_conn() as conn:
                        conn.execute("UPDATE products SET availability=? WHERE product_id=?", (new, r["product_id"]))
                    log_activity(current_user_id, "Changed Availability", f'{r["product_name"]}: {new}')
                    st.rerun()
                if d.popover("🗑️").button("Confirm delete", key=f"del_prod_{r['product_id']}"):
                    _delete_product(get_conn, r["product_id"])
                    log_activity(current_user_id, "Removed Product", r["product_name"])
                    _flash(f'Removed **{r["product_name"]}**.')
        else:
            st.info("No products have been added.")

        # --- EDIT DETAILS OF ANY EXISTING PRODUCT ---
        if rows and cmap:
            with st.expander("✏️ Edit Product Details", expanded=False):
                by_id = {r["product_id"]: r for r in rows}
                pid = st.selectbox("Product to edit", list(by_id), format_func=lambda i: by_id[i]["product_name"])
                p = by_id[pid]
                names = list(cmap)
                index = next((n for n, c in enumerate(names) if cmap[c] == p["category_id"]), 0)
                new_cat = st.selectbox("New category", names, index=index, key=f"edit_cat_{pid}")
                new_name = st.text_input("New name", p["product_name"], key=f"edit_name_{pid}")
                new_desc = st.text_area("New description", p["description"] or "", key=f"edit_desc_{pid}")
                new_price = st.number_input(
                    "New price (₱)", min_value=0.0, value=float(p["price"]), step=5.0, key=f"edit_price_{pid}"
                )
                if st.button("Save Changes", type="primary"):
                    if not new_name.strip():
                        st.warning("Enter a product name.")
                    else:
                        try:
                            with get_conn() as conn:
                                conn.execute(
                                    "UPDATE products SET category_id=?,product_name=?,description=?,price=? WHERE product_id=?",
                                    (cmap[new_cat], new_name.strip(), new_desc.strip(), new_price, pid),
                                )
                            log_activity(current_user_id, "Edited Product", new_name.strip())
                            _flash("Changes saved.")
                        except sqlite3.IntegrityError as e:
                            st.error(f"Could not save: {e}")

        # --- UPDATE PHOTO FOR ANY EXISTING PRODUCT ---
        st.divider()
        st.subheader("🖼️ Update Existing Product Photo")
        if rows:
            edit_map = {r["product_name"]: r["product_id"] for r in rows}
            target_prod = st.selectbox("Select existing product", list(edit_map.keys()), key="edit_img_prod")
            new_file = st.file_uploader(
                "Upload new photo",
                type=["png", "jpg", "jpeg", "webp"],
                key="edit_img_file",
            )
            new_url = st.text_input("Or paste new image URL", placeholder="https://...", key="edit_img_url")

            if st.button("Save Product Photo", type="primary", use_container_width=True):
                final_img = _save_uploaded_image(new_file, new_url)
                if not final_img:
                    st.warning("Please upload a photo or paste an image link first.")
                else:
                    with get_conn() as conn:
                        conn.execute(
                            "UPDATE products SET image_url = ? WHERE product_id = ?",
                            (final_img, edit_map[target_prod]),
                        )
                    log_activity(current_user_id, "Updated Product Photo", target_prod)
                    _flash(f"Photo updated for **{target_prod}**!")
        else:
            st.info("Add a product first to update its photo.")

    # ==========================================================================
    # BOTTOM: PRODUCT COST & ESTIMATED PROFIT TABLE
    # ==========================================================================
    with st.container(border=True):
        st.subheader("Product Cost & Estimated Profit")
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT p.product_name, p.price,
                COALESCE(SUM(ri.quantity_used * COALESCE((
                    SELECT pi.unit_cost FROM purchase_items pi
                    JOIN purchases pu ON pu.purchase_id = pi.purchase_id
                    WHERE pi.ingredient_id = ri.ingredient_id AND pu.status = 'Received'
                    ORDER BY pi.purchase_item_id DESC LIMIT 1
                ), 0)), 0) AS ingredient_cost
                FROM products p
                LEFT JOIN recipe_items ri ON ri.product_id = p.product_id
                WHERE p.is_deleted = 0
                GROUP BY p.product_id
                ORDER BY p.product_name
                """
            ).fetchall()

        if rows:
            df = pd.DataFrame([dict(r) for r in rows])
            df["Estimated Profit"] = df["price"] - df["ingredient_cost"]
            df.columns = [
                "Product",
                "Selling Price (₱)",
                "Ingredient Cost (₱)",
                "Estimated Profit (₱)",
            ]
            st.dataframe(
                df.style.format(
                    {
                        "Selling Price (₱)": "₱{:,.2f}",
                        "Ingredient Cost (₱)": "₱{:,.2f}",
                        "Estimated Profit (₱)": "₱{:,.2f}",
                    }
                ),
                use_container_width=True,
                hide_index=True,
            )
            st.caption(
                "Estimate only: it uses the latest received purchase cost and does not include labor, rent, or utilities."
            )
        else:
            st.info("Cost estimates appear after you add products and recipe ingredients.")
