from pathlib import Path
import sqlite3
import pandas as pd
import streamlit as st


def _ensure_image_column(get_conn):
    with get_conn() as conn:
        try:
            conn.execute("ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass


def _save_uploaded_image(uploaded_file, link_text):
    final_img = link_text.strip()
    if uploaded_file is not None:
        img_dir = Path("static/products")
        img_dir.mkdir(parents=True, exist_ok=True)
        save_path = img_dir / uploaded_file.name
        save_path.write_bytes(uploaded_file.getbuffer())
        final_img = str(save_path)
    return final_img


def render_menu_tab(current_user_id, get_conn, log_activity):
    _ensure_image_column(get_conn)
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
                    st.success("Category saved.")
                    st.rerun()
                except sqlite3.IntegrityError:
                    st.error("That category already exists.")

        # --- REMOVE CATEGORY WITH 🗑️ ICON ---
        with get_conn() as conn:
            cat_rows = conn.execute(
                """
                SELECT c.category_id, c.category_name, COUNT(p.product_id) AS item_count
                FROM categories c
                LEFT JOIN products p ON c.category_id = p.category_id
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
                                conn.execute("DELETE FROM categories WHERE category_id=?", (cr["category_id"],))
                            log_activity(current_user_id, "Removed Category", cr["category_name"])
                            st.success(f'Removed category **{cr["category_name"]}**.')
                            st.rerun()

        st.divider()
        st.subheader("Add Product")
        with get_conn() as conn:
            cats = conn.execute("SELECT category_id,category_name FROM categories ORDER BY category_name").fetchall()

        if cats:
            cmap = {r["category_name"]: r["category_id"] for r in cats}
            category = st.selectbox("Category", list(cmap))
            name = st.text_input("Product name", key="new_product_name")
            detail = st.text_area("Short description", key="new_product_desc", height=75)
            price = st.number_input("Selling price (₱)", min_value=0.0, value=100.0, step=5.0)
            status = st.selectbox("Availability", ["Available", "Unavailable"])

            # Optional image upload or link for new product
            img_file = st.file_uploader(
                "Upload product photo (optional)",
                type=["png", "jpg", "jpeg", "webp"],
                key="new_prod_file",
            )
            img_link = st.text_input("Or paste image URL", placeholder="https://...", key="new_prod_url")

            if st.button("Add Product", type="primary"):
                if not name.strip():
                    st.warning("Enter a product name.")
                else:
                    final_img = _save_uploaded_image(img_file, img_link)
                    with get_conn() as conn:
                        conn.execute(
                            """INSERT INTO products(category_id,product_name,description,price,availability,image_url)
                               VALUES(?,?,?,?,?,?)""",
                            (cmap[category], name.strip(), detail.strip(), price, status, final_img),
                        )
                    log_activity(current_user_id, "Added Product", name.strip())
                    st.success("Product added.")
                    st.rerun()
        else:
            st.info("Add a category before adding products.")

    # ==========================================================================
    # RIGHT COLUMN: RECIPES, AVAILABILITY/REMOVAL & UPDATE EXISTING PHOTO
    # ==========================================================================
    with right.container(border=True):
        st.subheader("Link Recipe Ingredients")
        with get_conn() as conn:
            products = conn.execute("SELECT product_id,product_name FROM products ORDER BY product_name").fetchall()
            ingredients = conn.execute("SELECT ingredient_id,ingredient_name,unit FROM ingredients ORDER BY ingredient_name").fetchall()

        if products and ingredients:
            pmap = {r["product_name"]: r["product_id"] for r in products}
            imap = {f'{r["ingredient_name"]} ({r["unit"]})': r["ingredient_id"] for r in ingredients}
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
                st.success("Recipe saved.")
                st.rerun()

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
                """SELECT p.product_id,p.product_name,c.category_name,p.price,p.availability
                   FROM products p JOIN categories c ON c.category_id=p.category_id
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
                if d.button("🗑️", key=f"del_prod_{r['product_id']}", help=f"Delete {r['product_name']}"):
                    try:
                        with get_conn() as conn:
                            conn.execute("DELETE FROM recipe_items WHERE product_id=?", (r["product_id"],))
                            conn.execute("DELETE FROM products WHERE product_id=?", (r["product_id"],))
                        log_activity(current_user_id, "Removed Product", r["product_name"])
                        st.success(f'Removed **{r["product_name"]}**.')
                        st.rerun()
                    except sqlite3.IntegrityError:
                        st.error(
                            f'Cannot delete **{r["product_name"]}** because it has past order records. '
                            "Set it to **Unavailable** instead so it hides from the menu."
                        )
        else:
            st.info("No products have been added.")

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
                    st.success(f"Photo updated for **{target_prod}**!")
                    st.rerun()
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

