// The page to sign in, in the language of the browser.

import { said, translatePage } from "./words.js";

const trouble = document.getElementById("trouble");
trouble.textContent = said(trouble.textContent);
translatePage();
