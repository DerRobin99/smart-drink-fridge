(() => {
    const form = document.querySelector("#refill, #receipt");
    const total = form?.querySelector("output");
    if (!total) return;
    const amounts = Array.from(form.querySelectorAll('input[name^="qty_"]'));
    function update() {
        let count = 0;
        for (const field of amounts) {
            count += field.valueAsNumber || 0;
            const row = field.closest("section");
            row.classList.toggle("shortage", field.validity.rangeOverflow);
            const product = row.querySelector("select");
            if (product) product.required = field.valueAsNumber > 0;
        }
        total.value = "× " + count;
        form.querySelector('button[type="submit"].plus').disabled = count <= 0;
    }
    // A keyboard scanner ending a line in a quantity field must not
    // submit the first button (which may connect another scanner).
    form.addEventListener("keydown", event => {
        if (event.key === "Enter" && event.target.type === "number") event.preventDefault();
    });
    form.addEventListener("input", update);
    update();
    const tools = document.getElementById("refill-tools");
    if (!tools) return;
    tools.hidden = false;
    const scan = document.getElementById("scan-input");
    const result = document.getElementById("scan-result");
    const codes = new Map(Object.entries(JSON.parse(document.getElementById("refill-barcodes").textContent)));
    scan.addEventListener("keydown", event => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        const code = codes.get(scan.value.trim());
        scan.value = "";
        const field = code && form.elements.namedItem("qty_" + code[0]);
        if (!field) {
            result.textContent = scan.dataset.unknown;
            return;
        }
        field.value = (field.valueAsNumber || 0) + code[1];
        field.dispatchEvent(new Event("input", {bubbles: true}));
        result.textContent = field.dataset.name + " × " + field.value + " / " + field.max;
        result.classList.toggle("shortage", !field.validity.valid);
    });
    for (const id of ["clear", "suggest"]) {
        document.getElementById(id).addEventListener("click", () => {
            amounts.forEach(field => { field.value = id === "clear" ? 0 : field.dataset.suggest; });
            result.textContent = "";
            form.dispatchEvent(new Event("input", {bubbles: true}));
        });
    }
})();
