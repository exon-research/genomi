"""Primary sequence lengths and SAM M5 values, used only for local sequence identity.

GRCh37 uses the Broad assembly19 dictionary. GRCh38 uses the concordant Broad
assembly38 and 1000 Genomes full analysis set dictionaries. Compare uppercase
sequence content, independent of FASTA wrapping, compression or header style.
See docs/reference-blocks.md for the public records and scope.
"""

PRIMARY = {
    "GRCh37": {
        "1": (249250621, "1b22b98cdeb4a9304cb5d48026a85128"),
        "2": (243199373, "a0d9851da00400dec1098a9255ac712e"),
        "3": (198022430, "fdfd811849cc2fadebc929bb925902e5"),
        "4": (191154276, "23dccd106897542ad87d2765d28a19a1"),
        "5": (180915260, "0740173db9ffd264d728f32784845cd7"),
        "6": (171115067, "1d3a93a248d92a729ee764823acbbc6b"),
        "7": (159138663, "618366e953d6aaad97dbe4777c29375e"),
        "8": (146364022, "96f514a9929e410c6651697bded59aec"),
        "9": (141213431, "3e273117f15e0a400f01055d9f393768"),
        "10": (135534747, "988c28e000e84c26d552359af1ea2e1d"),
        "11": (135006516, "98c59049a2df285c76ffb1c6db8f8b96"),
        "12": (133851895, "51851ac0e1a115847ad36449b0015864"),
        "13": (115169878, "283f8d7892baa81b510a015719ca7b0b"),
        "14": (107349540, "98f3cae32b2a2e9524bc19813927542e"),
        "15": (102531392, "e5645a794a8238215b2cd77acb95a078"),
        "16": (90354753, "fc9b1a7b42b97a864f56b348b06095e6"),
        "17": (81195210, "351f64d4f4f9ddd45b35336ad97aa6de"),
        "18": (78077248, "b15d4b2d29dde9d3e4f93d1d0f2cbc9c"),
        "19": (59128983, "1aacd71f30db8e561810913e0b72636d"),
        "20": (63025520, "0dec9660ec1efaaf33281c0d5ea2560f"),
        "21": (48129895, "2979a6085bfe28e3ad6f552f361ed74d"),
        "22": (51304566, "a718acaa6135fdca8357d5bfe94211dd"),
        "X": (155270560, "7e0e2e580297b7764e31dbc80c2540dd"),
        "Y": (59373566, "1fa3474750af0948bdf97d5a0ee52e51"),
        "MT": (16569, "c68f52674c9fb33aef52dcf399755519"),
    },
    "GRCh38": {
        "1": (248956422, "6aef897c3d6ff0c78aff06ac189178dd"),
        "2": (242193529, "f98db672eb0993dcfdabafe2a882905c"),
        "3": (198295559, "76635a41ea913a405ded820447d067b0"),
        "4": (190214555, "3210fecf1eb92d5489da4346b3fddc6e"),
        "5": (181538259, "a811b3dc9fe66af729dc0dddf7fa4f13"),
        "6": (170805979, "5691468a67c7e7a7b5f2a3a683792c29"),
        "7": (159345973, "cc044cc2256a1141212660fb07b6171e"),
        "8": (145138636, "c67955b5f7815a9a1edfaa15893d3616"),
        "9": (138394717, "6c198acf68b5af7b9d676dfdd531b5de"),
        "10": (133797422, "c0eeee7acfdaf31b770a509bdaa6e51a"),
        "11": (135086622, "1511375dc2dd1b633af8cf439ae90cec"),
        "12": (133275309, "96e414eace405d8c27a6d35ba19df56f"),
        "13": (114364328, "a5437debe2ef9c9ef8f3ea2874ae1d82"),
        "14": (107043718, "e0f0eecc3bcab6178c62b6211565c807"),
        "15": (101991189, "f036bd11158407596ca6bf3581454706"),
        "16": (90338345, "db2d37c8b7d019caaf2dd64ba3a6f33a"),
        "17": (83257441, "f9a0fb01553adb183568e3eb9d8626db"),
        "18": (80373285, "11eeaa801f6b0e2e36a1138616b8ee9a"),
        "19": (58617616, "85f9f4fc152c58cb7913c06d6b98573a"),
        "20": (64444167, "b18e6c531b0bd70e949a7fc20859cb01"),
        "21": (46709983, "974dc7aec0b755b19f031418fdedf293"),
        "22": (50818468, "ac37ec46683600f808cdd41eac1d55cd"),
        "X": (156040895, "2b3a55ff7f58eb308420c8a9b11cac50"),
        "Y": (57227415, "ce3e31103314a704255f3cd90369ecce"),
        "MT": (16569, "c68f52674c9fb33aef52dcf399755519"),
    },
}
