#!/usr/bin/env python3

import os
import re
import shutil
import tempfile
import subprocess
import urllib.parse
from datetime import datetime

import click
import ruamel.yaml as yaml
import requests
import jinja2

here = os.path.abspath(os.path.dirname(__file__))


def apply_to_leaves(nested, func):
    stack = [nested]

    def isscalar(v):
        return not hasattr(v, "__iter__") or isinstance(v, str)

    while stack:
        item = stack.pop()

        if isinstance(item, list):
            stack.extend(item)

        elif isinstance(item, dict):
            static_items = list(item.items())
            for key, val in static_items:
                if isscalar(val):
                    item[key] = func(key, val)
                else:
                    stack.append(val)

    return nested


def parse_config(content_file, config_file):
    with open(content_file, "r") as f:
        contents = yaml.safe_load(f)

    def convert_datetime(key, val):
        if key not in {"start", "end", "date"} or val is None:
            return val

        return datetime.strptime(val, "%d-%m-%Y")

    def handle_whitespace(key, val):
        if not isinstance(val, str):
            return val

        return val.replace("\n", "\n\n").strip()

    def escape_special_chars(key, val):
        if not isinstance(val, str):
            return val

        val = val.replace("&", "\\&")
        return val

    with open(config_file, "r") as f:
        config = yaml.safe_load(f)

    template = os.path.join(here, "templates", f"{config['template']}.tex.in")

    for key, vals in config["contents"].items():
        contents[key] = {v: contents[key][v] for v in vals}

    contents = apply_to_leaves(contents, convert_datetime)
    contents = apply_to_leaves(contents, handle_whitespace)
    contents = apply_to_leaves(contents, escape_special_chars)
    return contents, template


def generate_latex(config, template_file, outdir, bibfile=None):
    latex_jinja_env = jinja2.Environment(
        block_start_string='\\BLOCK{',
        block_end_string='}',
        variable_start_string='\\VAR{',
        variable_end_string='}',
        comment_start_string='\\#{',
        comment_end_string='}',
        line_statement_prefix='%%',
        line_comment_prefix='%#',
        trim_blocks=True,
        autoescape=False,
        loader=jinja2.FileSystemLoader(os.path.dirname(template_file))
    )

    template = latex_jinja_env.get_template(os.path.basename(template_file))
    outstr = template.render(**config, today=datetime.now())
    outfile = os.path.join(outdir, "cv.tex")

    with open(outfile, "w") as f:
        f.write(outstr)

    return outfile


def compile_latex(infile, outdir):
    outfile = os.path.join(outdir, "cv.pdf")

    subprocess.run([
        "latexmk",
        "-jobname=cv",
        "-xelatex",
        f"-output-directory={outdir}",
        infile,
    ], check=True)

    return outfile


def generate_bibliography(config, outdir):
    if not config.get("publications"):
        return None

    outstr = []

    for pub in config["publications"].values():
        if "doi" in pub:
            pubstr = doi_to_bibtex(pub["doi"])
        elif "bibtex" in pub:
            pubstr = pub["bibtex"]
        else:
            print("Warning: encountered publication without DOI or bibtex")
            continue

        if pub.get("preprint"):
            pubstr = tag_keyword(pubstr, "preprint")
            # arXiv metadata arrives as @misc, which biblatex sets in italics;
            # @unpublished renders like an article title
            pubstr = re.sub(r"^\@misc\{", "@unpublished{", pubstr, count=1)

        outstr.append(pubstr)

    outstr = "\n".join(outstr)
    outfile = os.path.join(outdir, "publications.bib")

    with open(outfile, "w") as f:
        f.write(outstr)

    return outfile


refcounter = 0


def tag_keyword(bibtex, keyword):
    """Tag an entry with a biblatex keyword so it can be filtered on render.

    Merges into an existing ``keywords`` field if present (some providers, e.g.
    arXiv, already populate one), otherwise injects a fresh field.
    """
    if re.search(r"keywords\s*=\s*\{", bibtex):
        return re.sub(
            r"(keywords\s*=\s*\{)",
            rf"\g<1>{keyword}, ",
            bibtex,
            count=1,
        )

    return re.sub(
        r"(^\@\w+\{[^,]+,)",
        rf"\1\n  keywords = {{{keyword}}},",
        bibtex,
        count=1,
        flags=re.MULTILINE,
    )


def doi_to_bibtex(doi):
    BASE_URL = "http://dx.doi.org/"

    url = urllib.parse.urljoin(BASE_URL, doi)
    headers = {"accept": "application/x-bibtex"}

    with requests.get(url, headers=headers) as res:
        res.raise_for_status()
        out = res.content.decode("utf-8").strip()

    if not out.startswith("@"):
        raise RuntimeError(f"got unexpected response for doi {doi}: {out}")

    # replace key with arbitrary unique value to avoid duplicates
    # (match the whole key up to the comma; some keys, e.g. arXiv's, are URLs)
    global refcounter
    out = re.sub(r"^\@(\w+)\{[^,]+", rf"@\1{{pub{refcounter}", out, count=1)
    refcounter += 1

    # remove wrong braces from month fields
    out = re.sub(r"[Mm]onth\s*=\s*\{(\w+)\},", r"month = \1,", out, count=1)

    return out


@click.command()
@click.argument("CONFIGFILE", type=click.Path(exists=True, resolve_path=True))
@click.option("-c", "--contents", type=click.Path(exists=True, resolve_path=True), default=os.path.join(here, "content.yaml"))
@click.option("-o", "--outfile", type=click.Path(writable=True, resolve_path=True), default=None)
@click.option("--keep-tempfiles", is_flag=True)
def main(configfile, contents, outfile, keep_tempfiles):
    if outfile is None:
        outname, _ = os.path.splitext(os.path.basename(configfile))
        if outname.startswith("config-"):
            outname = outname[7:]

        outfile = os.path.join(here, "generated", f"{outname}.pdf")

    tmpdir = tempfile.mkdtemp()
    os.chdir(tmpdir)

    if keep_tempfiles:
        print(f" > Writing files to {tmpdir}")

    try:
        config, template = parse_config(contents, configfile)
        bibfile = generate_bibliography(config, tmpdir)
        texfile = generate_latex(config, template, tmpdir, bibfile=bibfile)
        out = compile_latex(texfile, tmpdir)
        shutil.copy(out, outfile)
    finally:
        if not keep_tempfiles:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
