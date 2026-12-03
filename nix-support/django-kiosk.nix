{ python3Packages, fetchurl }:

let
    pname = "django-kiosk";
    version = "0.1.0";
    src = fetchurl {
        url = "https://github.com/f-klubben/django-kiosk/archive/dc48b4721566b47f453fb21f5a54b9eed93832d0.tar.gz";
        sha256 = "sha256-U8sE8c7zsSG3C71ntcH6k/2bOFPpM8++1oS2YutdbUU=";
    };
in

python3Packages.buildPythonPackage {
    inherit pname version src;
    pyproject = true;
    build-system = [ python3Packages.setuptools ];
    doCheck = false;
    propagatedBuildInputs = [ python3Packages.django ];
}
