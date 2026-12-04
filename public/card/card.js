document.getElementById("saveContact")?.addEventListener("click", () => {
  const vcard = [
    "BEGIN:VCARD",
    "VERSION:3.0",
    "N:Tiwari;Abhey;;;",
    "FN:Abhey Tiwari",
    "ORG:Independent Developer",
    "TITLE:AI Systems Builder",
    "TEL;TYPE=CELL:+919810440326",
    "EMAIL;TYPE=INTERNET:abheytiwarikvs@gmail.com",
    "URL:https://portfolio-website-ckqp.onrender.com/",
    "URL;TYPE=GitHub:https://github.com/AbheyTiwari",
    "URL;TYPE=LinkedIn:https://www.linkedin.com/in/abheytiwari/",
    "END:VCARD",
  ].join("\r\n");
  const blob = new Blob([vcard], { type: "text/vcard;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "Abhey-Tiwari.vcf";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
});
