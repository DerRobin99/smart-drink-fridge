(() => {
    const form = document.querySelector("[data-preview]");
    if (form) {
        const server = form.querySelector("[data-server]");
        const update = () => {
            const engine = form.elements.engine.value;
            const local = engine === "sqlite";
            server.hidden = server.disabled = local;
            form.querySelector("[data-local]").hidden = !local;
            form.elements.port.placeholder = engine === "mariadb" ? "3306" : "5432";
            for (const field of ["host", "database", "user", "db_password"]) {
                form.elements[field].required = !local;
            }
        };
        form.addEventListener("change", (event) => {
            if (event.target.name === "engine") update();
        });
        update();
    }
    const confirmation = document.querySelector("[data-switch]");
    confirmation?.addEventListener("submit", () => {
        confirmation.querySelector("button").disabled = true;
        confirmation.querySelector("[role=status]").hidden = false;
        confirmation.setAttribute("aria-busy", "true");
    });
})();
